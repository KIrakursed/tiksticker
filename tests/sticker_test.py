# -*- coding: utf-8 -*-
"""Тест конвертации готовых стикеров TikTok (картинки/анимации) в формат WhatsApp."""
import io
import sys
import threading
import http.server
import socketserver

import requests
from PIL import Image, ImageDraw

BASE = "http://127.0.0.1:8000"
ok = True

def check(name, cond, extra=""):
    global ok
    mark = "✅" if cond else "❌"
    if not cond:
        ok = False
    print(f"{mark} {name} {extra}")

# --- тестовые изображения: GIF-анимация и PNG с прозрачностью ---
frames = []
for i in range(6):
    im = Image.new("RGBA", (400, 400), (0, 0, 0, 0))
    d = ImageDraw.Draw(im)
    d.ellipse([50 + i * 30, 100, 200 + i * 30, 250], fill=(254, 44, 85, 255))
    frames.append(im)
gif_buf = io.BytesIO()
frames[0].save(gif_buf, "GIF", save_all=True, append_images=frames[1:], duration=100, loop=0)
gif_bytes = gif_buf.getvalue()

png_buf = io.BytesIO()
im = Image.new("RGBA", (400, 400), (0, 0, 0, 0))
d = ImageDraw.Draw(im)
d.ellipse([60, 60, 340, 340], fill=(37, 244, 238, 255))
im.save(png_buf, "PNG")
png_bytes = png_buf.getvalue()

# --- 1. загрузка файлами ---
r = requests.post(BASE + "/api/sticker/from-files",
                  files=[("files", ("anim.gif", gif_bytes, "image/gif")),
                         ("files", ("static.png", png_bytes, "image/png"))])
data = r.json()
check("POST /api/sticker/from-files", r.status_code == 200, f"→ {len(data['stickers'])} ок, {len(data['errors'])} ошибок")
check("обе картинки сконвертированы", len(data["stickers"]) == 2 and not data["errors"])

anim_st, static_st = data["stickers"]
raw = requests.get(BASE + anim_st["url"]).content
im = Image.open(io.BytesIO(raw))
check("GIF → анимированный webp ≤500 КБ", anim_st["animated"] and anim_st["kb"] <= 500,
      f"kb={anim_st['kb']}, frames={im.n_frames}")
check("анимация 512×512", im.size == (512, 512))

raw2 = requests.get(BASE + static_st["url"]).content
im2 = Image.open(io.BytesIO(raw2))
alpha_min = im2.getchannel("A").getextrema()[0]
check("PNG → статика ≤100 КБ с прозрачностью", not static_st["animated"] and static_st["kb"] <= 100 and alpha_min < 255,
      f"kb={static_st['kb']}, alpha_min={alpha_min}")

# --- 2. загрузка по URL (локальный мини-сервер отдаёт тот же GIF) ---
class H(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200)
        self.send_header("Content-Type", "image/gif")
        self.end_headers()
        self.wfile.write(gif_bytes)
    def log_message(self, *a): pass

srv = socketserver.TCPServer(("127.0.0.1", 0), H)
port = srv.server_address[1]
threading.Thread(target=srv.serve_forever, daemon=True).start()

r = requests.post(BASE + "/api/sticker/from-urls", json={
    "urls": [f"http://127.0.0.1:{port}/test.gif", "https://127.0.0.1:1/bad.gif",
             "https://www.tiktok.com/@user/video/123"]
})
data = r.json()
check("from-urls: стикер скачан", len(data["stickers"]) == 1)
check("from-urls: битый url → ошибка", len(data["errors"]) == 2)
check("from-urls: видео-ссылка → подсказка", any("Видео в стикеры" in e["error"] for e in data["errors"]),
      f"→ {[e['error'] for e in data['errors']]}")
srv.shutdown()

# --- 3. пак из готовых стикеров ---
sids = [anim_st["sid"], static_st["sid"]] + data["stickers"][0:1] and \
       [anim_st["sid"], static_st["sid"], data["stickers"][0]["sid"]]
r = requests.post(BASE + "/api/pack", json={"name": "TikTok стикеры", "author": "t", "sids": sids})
pk = r.json()
check("пак из TikTok-стикеров собирается", r.status_code == 200, f"→ {pk}")
zr = requests.get(BASE + pk["zip_url"])
import zipfile
zf = zipfile.ZipFile(io.BytesIO(zr.content))
anim_name = [n for n in zf.namelist() if n.endswith("sticker_01.webp")][0]
raw3 = zf.read(anim_name)
im3 = Image.open(io.BytesIO(raw3))
check("в пака webp-анимация с альфой дошла", getattr(im3, "is_animated", False) and im3.getchannel("A").getextrema()[0] < 255)

print("\nИТОГ:", "ВСЕ ПРОВЕРКИ ПРОЙДЕНЫ" if ok else "ЕСТЬ ПРОВАЛЫ")
sys.exit(0 if ok else 1)
