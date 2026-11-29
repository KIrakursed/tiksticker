#!/usr/bin/env bash
# TikSticker: FastAPI + встроенный ffmpeg (imageio-ffmpeg) на 0.0.0.0:3000
set -euo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")"

export PYTHONPATH="$PWD/vendor${PYTHONPATH:+:$PYTHONPATH}"
export PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1
export PORT="${PORT:-3000}"
export DATA_DIR="${DATA_DIR:-$PWD/data}"
mkdir -p "$DATA_DIR"

# ffmpeg идёт в пакете частями по 20MB — собираем и проверяем запускаемость
# (/data может быть смонтирован noexec — тогда пробуем /tmp и /app)
FF=""
for cand in "$DATA_DIR/ffmpeg" "/tmp/ffmpeg-tiksticker" "$PWD/ffmpeg"; do
  if [ ! -x "$cand" ] && ls "$PWD"/ffparts/ffmpeg.part_* >/dev/null 2>&1; then
    cat "$PWD"/ffparts/ffmpeg.part_* > "$cand" 2>/dev/null || true
    chmod +x "$cand" 2>/dev/null || true
  fi
  if [ -x "$cand" ] && "$cand" -version >/dev/null 2>&1; then
    FF="$cand"
    break
  fi
done
if [ -n "$FF" ]; then
  export IMAGEIO_FFMPEG_EXE="$FF"
  echo "ffmpeg ready: $FF"
else
  echo "WARNING: ffmpeg не собрался — видео-режим будет недоступен"
fi

exec python3 -m uvicorn app:app --host 0.0.0.0 --port "$PORT" --log-level warning
