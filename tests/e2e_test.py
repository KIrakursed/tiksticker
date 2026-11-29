# -*- coding: utf-8 -*-
"""Сквозной тест API TikSticker: upload → create (static/anim) → auto → pack → проверка ZIP."""
import io
import json
import sys
import zipfile
from pathlib import Path

import requests

BASE = "http://127.0.0.1:8000"
TEST_VIDEO = Path(__file__).resolve().parent / "test_video.mp4"

ok = True

def check(name, cond, extra=""):
    global ok
    mark = "✅" if cond else "❌"
    if not cond:
        ok = False
    print(f"{mark} {name} {extra}")

# 1. главная страница
r = requests.get(BASE + "/")
check("GET / отдаёт HTML", r.status_code == 200 and "TikSticker" in r.text)

# 2. загрузка видео
with open(TEST_VIDEO, "rb") as f:
    r = requests.post(BASE + "/api/upload", files={"file": ("test_video.mp4", f, "video/mp4")})
data = r.json()
check("POST /api/upload", r.status_code == 200, f"→ {data}")
mid = data["mid"]
check("длительность распознана", 5.5 < data.get("duration", 0) < 6.5, f"duration={data.get('duration'):.2f}")

# 3. видео с Range-запросом (скраббинг)
r = requests.get(BASE + data["video_url"], headers={"Range": "bytes=0-1023"})
check("Range-запрос видео → 206", r.status_code == 206 and len(r.content) == 1024)

# 4. статичный стикер
r = requests.post(BASE + "/api/create", json={"kind": "static", "mid": mid, "t": 2.0})
s = r.json()
check("POST /api/create static", r.status_code == 200, f"→ kb={s.get('kb')}")
check("статика ≤100 КБ", s.get("kb", 1e9) <= 100)
w = requests.get(BASE + s["url"]).content
from PIL import Image
im = Image.open(io.BytesIO(w))
check("статик 512×512 WebP", im.size == (512, 512) and im.format == "WEBP", f"{im.format} {im.size}")

# 5. анимированный стикер (отрезок 1–3.5 с)
r = requests.post(BASE + "/api/create", json={"kind": "anim", "mid": mid, "start": 1.0, "end": 3.5})
a = r.json()
check("POST /api/create anim", r.status_code == 200, f"→ kb={a.get('kb')}")
check("анимация ≤500 КБ", a.get("kb", 1e9) <= 500)
check("анимация помечена animated", a.get("animated") is True)
aw = requests.get(BASE + a["url"]).content
im = Image.open(io.BytesIO(aw))
check("анимированный WebP 512×512", im.size == (512, 512) and getattr(im, "is_animated", False),
      f"frames={getattr(im, 'n_frames', 1)}")

# 6. авто-пак
r = requests.post(BASE + "/api/auto?mid=" + mid, json={})
auto = r.json()
check("POST /api/auto → 6 стикеров", r.status_code == 200 and len(auto["stickers"]) == 6)

# 7. сборка пака из 3+ стикеров
sids = [s["sid"], a["sid"]] + [x["sid"] for x in auto["stickers"][:2]]
r = requests.post(BASE + "/api/pack", json={"name": "Тест пак 🎵", "author": "QA", "sids": sids})
pk = r.json()
check("POST /api/pack", r.status_code == 200, f"→ {pk}")
zr = requests.get(BASE + pk["zip_url"])
check("ZIP скачивается", r.status_code == 200 and zr.status_code == 200 and zr.content[:2] == b"PK")
zf = zipfile.ZipFile(io.BytesIO(zr.content))
names = zf.namelist()
webps = [n for n in names if n.endswith(".webp") and "tray" not in n]
pngs = [n for n in names if n.endswith(".png")]
check("в ZIP: 4 webp + png + tray + manifest",
      len(webps) == 4 and len(pngs) == 4 and "tray.webp" in " ".join(names)
      and any(n.endswith("manifest.json") for n in names), f"files={names}")
man = json.loads(zf.read([n for n in names if n.endswith("manifest.json")][0]))
check("manifest: name/author на месте", man["name"] and man["author"], f"name={man['name']}")
static_files = [n for n in webps if Path(n).name.startswith(("sticker_01", "sticker_03", "sticker_04", "sticker_05"))]
smax = max(zf.getinfo(n).file_size for n in static_files) / 1024
check("статика в ZIP ≤100 КБ", smax <= 100, f"max={smax:.0f} КБ")
anim_kb = zf.getinfo(webps[1]).file_size / 1024  # sticker_02 — анимированный
check("анимация в ZIP ≤500 КБ", anim_kb <= 500, f"{anim_kb:.0f} КБ")

# 8. ошибки
r = requests.post(BASE + "/api/create", json={"kind": "anim", "mid": mid, "start": 1.0, "end": 1.1})
check("короткий отрезок → 400", r.status_code == 400, f"→ {r.json().get('detail')}")
r = requests.post(BASE + "/api/fetch", json={"url": "https://example.com/x"})
check("не-TikTok ссылка → 400", r.status_code == 400, f"→ {r.json().get('detail')}")

print("\nИТОГ:", "ВСЕ ПРОВЕРКИ ПРОЙДЕНЫ" if ok else "ЕСТЬ ПРОВАЛЫ")
sys.exit(0 if ok else 1)
