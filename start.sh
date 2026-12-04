#!/usr/bin/env bash
set -euo pipefail

APP_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$APP_DIR"

mkdir -p data/snapshots

if ! command -v ffmpeg >/dev/null 2>&1; then
  echo "[ERROR] ffmpeg tidak ditemukan. Install terlebih dahulu (mis. apt install -y ffmpeg)." >&2
  exit 1
fi

if [ -x "$APP_DIR/.venv/bin/python" ]; then
  exec "$APP_DIR/.venv/bin/python" -u server.py
elif command -v python3 >/dev/null 2>&1; then
  exec python3 -u server.py
else
  exec python -u server.py
fi
