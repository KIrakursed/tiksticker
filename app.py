# -*- coding: utf-8 -*-
"""
TikSticker — конвертер видео из TikTok в стикеры для WhatsApp.

Запуск:  python app.py  →  http://127.0.0.1:8000
"""
import io
import json
import os
import re
import socket
import uuid
import zipfile
from pathlib import Path
from urllib.parse import quote

import imageio.v2 as iio
import requests
from fastapi import FastAPI, File, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse, RedirectResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from PIL import Image
from pydantic import BaseModel

BASE_DIR = Path(__file__).resolve().parent
STATIC_DIR = BASE_DIR / "static"
# в облаке пишем только в $DATA_DIR (временное, но гарантированно writable хранилище)
RUNTIME_DIR = Path(os.environ.get("DATA_DIR") or BASE_DIR)
WORK_DIR = RUNTIME_DIR / "work"
MEDIA_DIR = WORK_DIR / "media"
STICKER_DIR = WORK_DIR / "stickers"
PACK_DIR = WORK_DIR / "packs"

for d in (MEDIA_DIR, STICKER_DIR, PACK_DIR):
    d.mkdir(parents=True, exist_ok=True)

# Лимиты спецификации стикеров WhatsApp
STATIC_MAX_KB = 100
ANIM_MAX_KB = 500
TRAY_MAX_KB = 50
SIZE = 512
TRAY_SIZE = 96
ANIM_MIN_S, ANIM_MAX_S = 0.5, 3.0
ALLOWED_VIDEO_EXT = {".mp4", ".mov", ".m4v", ".webm"}

TIKTOK_HOST_RE = re.compile(r"(^|\.)(tiktok\.com|tiktokv\.com)$", re.I)

app = FastAPI(title="TikSticker")


# ---------------------------------------------------------------- утилиты

def new_id() -> str:
    return uuid.uuid4().hex[:12]


def check_media(mid: str) -> Path:
    """Находит файл медиа по id (видео или папка с фото)."""
    for ext in (".mp4", ".webm", ".mov", ".m4v"):
        p = MEDIA_DIR / f"{mid}{ext}"
        if p.exists():
            return p
    d = MEDIA_DIR / mid
    if d.is_dir():
        return d
    raise HTTPException(404, "Медиа не найдено — загрузи его заново")


def video_meta(path: Path) -> tuple[float, float]:
    """(fps, длительность_сек)"""
    reader = iio.get_reader(str(path))
    try:
        meta = reader.get_meta_data()
        fps = float(meta.get("fps") or 30)
        dur = float(meta.get("duration") or 0)
    except Exception:
        fps, dur = 30.0, 0.0
    finally:
        reader.close()
    return fps, dur


def grab_frames_multi(path: Path, times: list[float]) -> list[Image.Image]:
    """Кадры для нескольких моментов за один проход по видео."""
    fps, _ = video_meta(path)
    want = sorted({max(0, int(round(t * fps))) for t in times})
    picked: dict[int, object] = {}
    last = None
    reader = iio.get_reader(str(path))
    try:
        for i, frame in enumerate(reader.iter_data()):
            last = frame
            for w in want:
                if w not in picked and i >= w:
                    picked[w] = frame
            if len(picked) == len(want):
                break
    finally:
        reader.close()
    if last is None:
        raise HTTPException(400, "Не удалось прочитать кадры из видео")
    return [Image.fromarray(picked.get(max(0, int(round(t * fps))), last)) for t in times]


def grab_frame(path: Path, t: float) -> Image.Image:
    """Кадр, ближайший к моменту t (секунд)."""
    fps, _ = video_meta(path)
    idx = max(0, int(round(t * fps)))
    last = None
    reader = iio.get_reader(str(path))
    try:
        for i, frame in enumerate(reader.iter_data()):
            last = frame
            if i == idx:
                return Image.fromarray(frame)
    finally:
        reader.close()
    if last is None:
        raise HTTPException(400, "Не удалось прочитать кадры из видео")
    return Image.fromarray(last)


def extract_segment(path: Path, start: float, end: float, target_fps: float = 10.0) -> list[Image.Image]:
    """Кадры отрезка [start; end] с частотой ~target_fps."""
    src_fps, _ = video_meta(path)
    step = max(1, int(round(src_fps / target_fps)))
    i0, i1 = int(start * src_fps), int(end * src_fps)
    frames = []
    reader = iio.get_reader(str(path))
    try:
        for i, frame in enumerate(reader.iter_data()):
            if i < i0:
                continue
            if i > i1 or len(frames) > int(ANIM_MAX_S * 30):  # жёсткий потолок кадров
                break
            if (i - i0) % step == 0:
                frames.append(Image.fromarray(frame))
    finally:
        reader.close()
    return frames


def square_512(img: Image.Image) -> Image.Image:
    """Центральный квадратный кроп → 512×512."""
    w, h = img.size
    s = min(w, h)
    left, top = (w - s) // 2, (h - s) // 2
    return img.crop((left, top, left + s, top + s)).resize((SIZE, SIZE), Image.LANCZOS)


def compress_static(img: Image.Image, max_kb: int = STATIC_MAX_KB) -> bytes:
    """WebP 512×512 с понижением quality до попадания в лимит."""
    best = b""
    for q in (90, 80, 70, 60, 50, 40, 30):
        buf = io.BytesIO()
        img.save(buf, "WEBP", quality=q, method=6)
        best = buf.getvalue()
        if len(best) <= max_kb * 1024:
            return best
    return best


def compress_anim(frames: list[Image.Image]) -> bytes:
    """Анимированный WebP ≤500 КБ: сначала режем fps, потом quality."""
    frames = frames[: int(ANIM_MAX_S * 30)]
    if len(frames) < 2:
        return compress_static(frames[0])
    best = b""
    for fps in (15, 12, 10, 8):
        sub = frames[: int(fps * ANIM_MAX_S)]
        if len(sub) < 2:
            continue
        for q in (80, 60, 45, 30):
            buf = io.BytesIO()
            sub[0].save(
                buf, "WEBP", save_all=True, append_images=sub[1:],
                duration=int(1000 / fps), loop=0, quality=q, method=6,
            )
            best = buf.getvalue()
            if len(best) <= ANIM_MAX_KB * 1024:
                return best
    return best


def first_frame(webp_bytes: bytes) -> Image.Image:
    im = Image.open(io.BytesIO(webp_bytes))
    im.seek(0)
    return im.convert("RGBA")


# ---------------------------------------------------------------- готовые стикеры TikTok (картинки с CDN)

MAX_INPUT_BYTES = 10 * 1024 * 1024


def load_image_frames(data: bytes) -> list[Image.Image]:
    """Кадры из картинки (GIF / анимированный WebP / APNG / статичное изображение), с альфой."""
    im = Image.open(io.BytesIO(data))
    if getattr(im, "is_animated", False):
        frames = []
        for i in range(min(im.n_frames, 90)):
            im.seek(i)
            frames.append(im.convert("RGBA"))
        return frames
    return [im.convert("RGBA")]


def sticker_from_image_bytes(data: bytes) -> dict:
    """Картинка (или анимация) из TikTok → стикер WhatsApp (webp 512, ≤100/≤500 КБ)."""
    frames = load_image_frames(data)
    prepared = [square_512(f) for f in frames]
    if len(prepared) > 1:
        webp = compress_anim(prepared)
        animated = True
    else:
        webp = compress_static(prepared[0])
        animated = False
    sid = new_id()
    (STICKER_DIR / f"{sid}.webp").write_bytes(webp)
    return {"sid": sid, "url": f"/stickers/{sid}.webp", "kb": round(len(webp) / 1024, 1),
            "animated": animated}


@app.post("/api/sticker/from-urls")
def api_sticker_from_urls(req: dict):
    """Скачивает готовые стикеры TikTok по адресам картинок и конвертирует в формат WhatsApp."""
    urls = req.get("urls") or []
    if not isinstance(urls, list) or not [u for u in urls if str(u).strip()]:
        raise HTTPException(400, "Список адресов пуст")
    stickers, errors = [], []
    for u in [str(u).strip() for u in urls if str(u).strip()][:30]:
        if "tiktok.com/" in u and "/video/" in u:
            errors.append({"url": u, "error": "это ссылка на видео — используй вкладку «Видео в стикеры»"})
            continue
        try:
            r = requests.get(u, timeout=25, headers={
                "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/120.0",
                "Referer": "https://www.tiktok.com/",
            })
            r.raise_for_status()
            data = r.content
            if len(data) > MAX_INPUT_BYTES:
                raise ValueError("файл больше 10 МБ")
            stickers.append(sticker_from_image_bytes(data))
        except Exception as e:
            msg = "не изображение (нужен GIF/WebP/PNG/JPG)" if "cannot identify image" in str(e) else str(e)
            errors.append({"url": u, "error": msg[:200]})
    return {"stickers": stickers, "errors": errors}


@app.post("/api/sticker/from-files")
def api_sticker_from_files(files: list[UploadFile] = File(...)):
    """Готовые стикеры TikTok из скачанных файлов (GIF/WebP/PNG/APNG)."""
    stickers, errors = [], []
    for f in files[:30]:
        try:
            data = f.file.read(MAX_INPUT_BYTES + 1)
            if len(data) > MAX_INPUT_BYTES:
                raise ValueError("файл больше 10 МБ")
            stickers.append(sticker_from_image_bytes(data))
        except Exception as e:
            errors.append({"url": f.filename or "?", "error": str(e)[:200]})
    return {"stickers": stickers, "errors": errors}


# ---------------------------------------------------------------- работа с TikTok

def resolve_tiktok_url(url: str) -> str:
    """Раскручивает короткие ссылки vm./vt. до полной."""
    if "://" not in url:
        url = "https://" + url
    host = url.split("://", 1)[1].split("/", 1)[0]
    if TIKTOK_HOST_RE.search(host.lower().replace("www.", "")) and "/video/" not in url and "/photo/" not in url:
        r = requests.get(url, allow_redirects=True, timeout=25,
                         headers={"User-Agent": "Mozilla/5.0"}, stream=True)
        r.close()
        url = r.url
    if "tiktok.com" not in url:
        raise HTTPException(400, "Это не похоже на ссылку TikTok")
    return url


def fetch_via_tikwm(url: str, mid: str) -> dict:
    """Скачивает видео/фото без водяного знака через публичный API tikwm.com."""
    try:
        r = requests.get("https://www.tikwm.com/api/", params={"url": url, "hd": 1},
                         timeout=25, headers={"User-Agent": "Mozilla/5.0"})
        data = r.json().get("data") or {}
    except Exception as e:
        raise HTTPException(502, f"Сервис скачивания недоступен ({e.__class__.__name__}). "
                                 "Скачай видео вручную и загрузи файлом.")
    if r.status_code != 200 or data.get("play") is None and not data.get("images"):
        raise HTTPException(400, "TikTok не отдал видео (возможно, пост удалён или приватный). "
                                 "Попробуй загрузить файл вручную.")

    base = "https://www.tikwm.com"
    images = data.get("images") or []
    if images:
        d = MEDIA_DIR / mid
        d.mkdir(exist_ok=True)
        photos = []
        for i, img_url in enumerate(images[:20]):
            dest = d / f"photo_{i}.jpg"
            rr = requests.get(img_url if img_url.startswith("http") else base + img_url, timeout=25)
            dest.write_bytes(rr.content)
            photos.append(f"/media/{mid}/photo_{i}.jpg")
        return {"kind": "photos", "mid": mid, "photos": photos}

    play = data.get("hdplay") or data.get("play") or ""
    if not play.startswith("http"):
        play = base + play
    dest = MEDIA_DIR / f"{mid}.mp4"
    rr = requests.get(play, timeout=60, headers={"User-Agent": "Mozilla/5.0"}, stream=True)
    with open(dest, "wb") as f:
        for chunk in rr.iter_content(1 << 16):
            f.write(chunk)
    fps, dur = video_meta(dest)
    return {"kind": "video", "mid": mid, "duration": dur, "fps": fps,
            "video_url": f"/media/{mid}/video.mp4"}


# ---------------------------------------------------------------- API

class FetchReq(BaseModel):
    url: str


class CreateReq(BaseModel):
    kind: str  # static | anim | photo
    mid: str
    t: float | None = None
    start: float | None = None
    end: float | None = None
    index: int | None = None


class PackReq(BaseModel):
    name: str
    author: str
    sids: list[str]


@app.post("/api/fetch")
def api_fetch(req: FetchReq):
    mid = new_id()
    full = resolve_tiktok_url(req.url)
    return fetch_via_tikwm(full, mid)


@app.post("/api/upload")
def api_upload(file: UploadFile = File(...)):
    mid = new_id()
    ext = Path(file.filename or "").suffix.lower()
    if ext not in ALLOWED_VIDEO_EXT:
        ext = ".mp4"
    dest = MEDIA_DIR / f"{mid}{ext}"
    with open(dest, "wb") as f:
        for chunk in iter(lambda: file.file.read(1 << 20), b""):
            f.write(chunk)
    if dest.stat().st_size == 0:
        raise HTTPException(400, "Файл пустой")
    try:
        fps, dur = video_meta(dest)
    except Exception:
        raise HTTPException(400, "Не удалось прочитать видео — поддерживаются MP4/MOV/WebM")
    return {"kind": "video", "mid": mid, "duration": dur, "fps": fps,
            "video_url": f"/media/{mid}/video.mp4"}


@app.post("/api/create")
def api_create(req: CreateReq):
    sid = new_id()
    src = check_media(req.mid)
    if req.kind == "photo":
        d = MEDIA_DIR / req.mid
        p = d / f"photo_{req.index or 0}.jpg"
        if not p.exists():
            raise HTTPException(404, "Фото не найдено")
        webp = compress_static(square_512(Image.open(p).convert("RGB")))
    elif req.kind == "static":
        webp = compress_static(square_512(grab_frame(src, req.t or 0)))
    elif req.kind == "anim":
        start, end = req.start or 0, req.end or 0
        if end - start < ANIM_MIN_S:
            raise HTTPException(400, f"Отрезок слишком короткий — минимум {ANIM_MIN_S} сек")
        end = min(end, start + ANIM_MAX_S)
        frames = extract_segment(src, start, end)
        if len(frames) < 2:
            raise HTTPException(400, "Не удалось вырезать кадры — выбери другой отрезок")
        webp = compress_anim([square_512(f) for f in frames])
    else:
        raise HTTPException(400, "Неизвестный тип стикера")

    (STICKER_DIR / f"{sid}.webp").write_bytes(webp)
    return {"sid": sid, "url": f"/stickers/{sid}.webp", "kb": round(len(webp) / 1024, 1),
            "animated": req.kind == "anim"}


@app.post("/api/auto")
def api_auto(mid: str):
    """Авто-пак: 6 статичных кадров, равномерно раскиданных по видео."""
    src = check_media(mid)
    _, dur = video_meta(src)
    if dur <= 0:
        raise HTTPException(400, "Не удалось определить длительность видео")
    times = [dur * (i + 0.5) / 6 for i in range(6)]
    out = []
    for t, img in zip(times, grab_frames_multi(src, times)):
        sid = new_id()
        webp = compress_static(square_512(img))
        (STICKER_DIR / f"{sid}.webp").write_bytes(webp)
        out.append({"sid": sid, "url": f"/stickers/{sid}.webp", "kb": round(len(webp) / 1024, 1),
                    "animated": False})
    return {"stickers": out}


@app.post("/api/pack")
def api_pack(req: PackReq):
    if not req.sids:
        raise HTTPException(400, "Список стикеров пуст")
    pid = new_id()
    slug = re.sub(r"[^\w\-]+", "_", req.name.strip() or "sticker-pack")[:40] or "sticker-pack"
    pdir = PACK_DIR / pid
    pdir.mkdir(exist_ok=True)

    files, png_files = [], []
    first_bytes = None
    for i, sid in enumerate(req.sids, 1):
        sp = STICKER_DIR / f"{sid}.webp"
        if not sp.exists():
            continue
        webp = sp.read_bytes()
        first_bytes = first_bytes or webp
        fname = f"sticker_{i:02d}.webp"
        (pdir / fname).write_bytes(webp)
        files.append(fname)
        png_files.append((fname, f"sticker_{i:02d}.png", first_frame(webp)))

    if not files:
        raise HTTPException(400, "Стикеры не найдены")

    # PNG-версии (некоторым стикер-мейкерам нужны они)
    for _, png_name, img in png_files:
        img.resize((SIZE, SIZE), Image.LANCZOS).save(pdir / png_name, "PNG")

    # иконка трэя 96×96
    tray = first_frame(first_bytes).resize((TRAY_SIZE, TRAY_SIZE), Image.LANCZOS)
    tray_bytes = compress_static(tray, TRAY_MAX_KB)
    (pdir / "tray.webp").write_bytes(tray_bytes)

    manifest = {
        "name": req.name.strip() or "TikSticker Pack",
        "author": req.author.strip() or "TikSticker",
        "tray": "tray.webp",
        "stickers": files,
        "emoji": ["😀", "🔥", "👍"],
    }
    (pdir / "manifest.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=2), "utf-8")

    zip_path = pdir / f"{slug}.zip"
    with zipfile.ZipFile(zip_path, "w", zipfile.ZIP_DEFLATED) as z:
        for f in sorted(pdir.iterdir()):
            if f.suffix == ".zip":
                continue
            z.write(f, f"{slug}/{f.name}")

    return {"pid": pid, "zip_url": f"/packs/{pid}/{slug}.zip", "count": len(files),
            "kb": round(zip_path.stat().st_size / 1024, 1)}


# ---------------------------------------------------------------- раздача файлов (с поддержкой Range для скраббинга видео)

from fastapi import Request


def file_response_with_range(request: Request, path: Path, media_type: str) -> StreamingResponse:
    size = path.stat().st_size
    start, end = 0, size - 1
    range_header = request.headers.get("range")
    status = 200
    if range_header:
        m = re.match(r"bytes=(\d*)-(\d*)", range_header)
        if m and (m.group(1) or m.group(2)):
            if m.group(1):
                start = int(m.group(1))
                end = int(m.group(2)) if m.group(2) else size - 1
            else:  # суффиксный диапазон "bytes=-N"
                start = max(0, size - int(m.group(2)))
            end = min(end, size - 1)
            status = 206

    def chunk_iter():
        with open(path, "rb") as f:
            f.seek(start)
            remaining = end - start + 1
            while remaining > 0:
                data = f.read(min(1 << 16, remaining))
                if not data:
                    break
                remaining -= len(data)
                yield data

    headers = {"Accept-Ranges": "bytes",
               "Content-Range": f"bytes {start}-{end}/{size}"}
    return StreamingResponse(chunk_iter(), status_code=status,
                             media_type=media_type, headers=headers)


@app.get("/")
def index():
    return FileResponse(STATIC_DIR / "index.html")


@app.get("/sw.js")
def sw_file():
    """Service worker обязан отдаваться из корня (scope /)."""
    return FileResponse(STATIC_DIR / "sw.js", media_type="application/javascript")


@app.get("/media/{mid}/video.mp4")
def media_video(request: Request, mid: str):
    src = check_media(mid)
    if src.is_dir():
        raise HTTPException(404, "Это фото-пост")
    return file_response_with_range(request, src, "video/mp4")


@app.get("/media/{mid}/photo_{index}.jpg")
def media_photo(mid: str, index: int):
    p = MEDIA_DIR / mid / f"photo_{index}.jpg"
    if not p.exists():
        raise HTTPException(404, "Фото не найдено")
    return FileResponse(p, media_type="image/jpeg")


@app.get("/stickers/{sid}.webp")
def sticker_file(sid: str):
    p = STICKER_DIR / f"{sid}.webp"
    if not p.exists():
        raise HTTPException(404, "Стикер не найден")
    return FileResponse(p, media_type="image/webp")


@app.get("/packs/{pid}/{fname}")
def pack_file(pid: str, fname: str):
    p = PACK_DIR / pid / fname
    if not p.exists() or "/" in fname or "\\" in fname:
        raise HTTPException(404, "Файл не найден")
    return FileResponse(p, filename=fname, media_type="application/zip")


app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")


# ---------------------------------------------------------------- запуск

def lan_ip() -> str:
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.connect(("8.8.8.8", 80))
        ip = s.getsockname()[0]
        s.close()
        return ip
    except Exception:
        return "127.0.0.1"


CERT_DIR = RUNTIME_DIR / "certs"


def local_ips() -> set:
    """Все IPv4-адреса этой машины (как ipaddress.IPv4Address)."""
    import ipaddress
    ips = {ipaddress.ip_address("127.0.0.1")}
    try:
        ips.add(ipaddress.ip_address(lan_ip()))
    except Exception:
        pass
    try:
        for info in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET):
            try:
                ips.add(ipaddress.ip_address(info[4][0]))
            except ValueError:
                pass
    except Exception:
        pass
    return ips


def ensure_certs() -> tuple[Path, Path, Path]:
    """Самоподписанный CA + серверный сертификат (SAN: localhost + все локальные IP).

    PWA и «Поделиться» из TikTok требуют HTTPS. Телефон один раз устанавливает
    наш CA — файл отдаётся по /ca.crt."""
    import datetime
    import ipaddress

    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import rsa
    from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID

    CERT_DIR.mkdir(exist_ok=True)
    key_p, crt_p = CERT_DIR / "server.key", CERT_DIR / "server.crt"

    ips = local_ips()
    # перегенерируем, если текущие IP не покрыты сертификатом
    if crt_p.exists():
        try:
            cert = x509.load_pem_x509_certificate(crt_p.read_bytes())
            ext = cert.extensions.get_extension_for_class(x509.SubjectAlternativeName).value
            covered = set()
            for s in ext:
                try:
                    covered.add(ipaddress.ip_address(s.value))
                except ValueError:
                    pass
            if ips <= covered:
                return key_p, crt_p, CERT_DIR / "ca.crt"
        except Exception:
            pass

    now = datetime.datetime.utcnow()

    def make_cert(subject_cn: str, *, issuer_name: "x509.Name | None" = None, is_ca: bool = False) -> tuple:
        key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, subject_cn),
                          x509.NameAttribute(NameOID.ORGANIZATION_NAME, "TikSticker")])
        builder = (x509.CertificateBuilder()
                   .subject_name(name).issuer_name(issuer_name or name)
                   .public_key(key.public_key())
                   .serial_number(x509.random_serial_number())
                   .not_valid_before(now - datetime.timedelta(days=1))
                   .not_valid_after(now + datetime.timedelta(days=825))
                   .add_extension(x509.BasicConstraints(ca=is_ca, path_length=None), critical=True))
        if is_ca:
            builder = builder.add_extension(x509.KeyUsage(
                digital_signature=True, key_cert_sign=True, crl_sign=True,
                content_commitment=False, key_encipherment=False, data_encipherment=False,
                key_agreement=False, encipher_only=False, decipher_only=False), critical=True)
        else:
            builder = builder.add_extension(x509.KeyUsage(
                digital_signature=True, key_encipherment=True,
                content_commitment=False, key_cert_sign=False, crl_sign=False,
                data_encipherment=False, key_agreement=False, encipher_only=False, decipher_only=False),
                critical=True)
            builder = builder.add_extension(x509.ExtendedKeyUsage([ExtendedKeyUsageOID.SERVER_AUTH]), critical=False)
        return key, builder

    # CA
    ca_key, ca_builder = make_cert("TikSticker CA", is_ca=True)
    ca_cert = ca_builder.sign(ca_key, hashes.SHA256())
    (CERT_DIR / "ca.key").write_bytes(ca_key.private_bytes(
        serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()))
    (CERT_DIR / "ca.crt").write_bytes(ca_cert.public_bytes(serialization.Encoding.PEM))

    # серверный сертификат, подписанный нашим CA
    srv_key, srv_builder = make_cert("TikSticker", issuer_name=ca_cert.subject)
    sans = [x509.DNSName("localhost")] + [x509.IPAddress(ip) for ip in ips]
    srv_builder = srv_builder.add_extension(x509.SubjectAlternativeName(sans), critical=False)
    srv_cert = srv_builder.sign(ca_key, hashes.SHA256())
    key_p.write_bytes(srv_key.private_bytes(
        serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()))
    crt_p.write_bytes(srv_cert.public_bytes(serialization.Encoding.PEM))
    return key_p, crt_p, CERT_DIR / "ca.crt"


@app.get("/ca.crt")
def ca_cert_file():
    p = CERT_DIR / "ca.crt"
    if not p.exists():
        ensure_certs()
    return FileResponse(p, media_type="application/x-x509-ca-cert", filename="tiksticker-ca.crt")


@app.get("/api/ffmpeg-health")
def ffmpeg_health():
    """Диагностика встроенного ffmpeg (для облака)."""
    import subprocess

    try:
        import imageio_ffmpeg

        exe = imageio_ffmpeg.get_ffmpeg_exe()
    except Exception as e:
        return {"ok": False, "error": f"binary not found: {e}"[:300]}
    try:
        out = subprocess.run([exe, "-version"], capture_output=True, text=True, timeout=10)
        first = (out.stdout or out.stderr).strip().splitlines()[:1]
    except Exception as e:
        return {"ok": False, "exe": exe, "exists": Path(exe).exists(),
                "error": f"{type(e).__name__}: {e}"[:300]}
    return {"ok": out.returncode == 0, "exe": exe, "exists": Path(exe).exists(),
            "version": first}


@app.get("/share")
def share_target(request: Request):
    """Приём «Поделиться» из TikTok (PWA share target): /share?title=&text=&url="""
    def q(k):
        return (request.query_params.get(k) or "").strip()
    url = q("url")
    if not url:
        m = re.search(r"https?://\S+", q("text") + " " + q("title"))
        url = m.group(0).rstrip(".,;:!?\"'»)") if m else ""
    return RedirectResponse("/?shared=" + quote(url, safe=""), status_code=302)


if __name__ == "__main__":
    import threading

    import uvicorn

    key_p, crt_p, ca_p = ensure_certs()
    ip = lan_ip()

    https = uvicorn.Config(app, host="0.0.0.0", port=8443,
                           ssl_certfile=str(crt_p), ssl_keyfile=str(key_p), log_level="warning")
    threading.Thread(target=uvicorn.Server(https).run, daemon=True).start()

    print()
    print("  ┌──────────────────────────────────────────────────────────┐")
    print("  │  TikSticker запущен 🎉                                   │")
    print(f"  │  На этом ПК:   http://127.0.0.1:8000                    │")
    print(f"  │  С телефона:   https://{ip}:8443              │")
    print("  │                                                          │")
    print("  │  Подключение телефона (Android):                         │")
    print(f"  │  1. Открой http://{ip}:8000/ca.crt            │")
    print("  │     → установи сертификат (Настройки → CA-сертификат)    │")
    print("  │  2. Открой https://" + f"{ip}:8443".ljust(35) + "│")
    print("  │  3. Chrome → меню → «Установить приложение»              │")
    print("  │  4. В TikTok: Поделиться → TikSticker 🚀                 │")
    print("  └──────────────────────────────────────────────────────────┘")
    print()
    uvicorn.run(app, host="0.0.0.0", port=int(os.environ.get("PORT", 8000)), log_level="warning")
