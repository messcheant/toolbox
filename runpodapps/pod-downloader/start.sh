#!/bin/bash
# Pod Downloader V2 — start script untuk RunPod.
# Cara pakai di pod:  cd /workspace/pod-downloader && bash start.sh
# Script ini: git pull (kalau ini repo git) -> pip install -> jalankan server.
# POD_DOWNLOADER_AUTO_INSTALL=1 mengaktifkan auto-install kebutuhan dasar
# (apt install aria2/git, git clone ComfyUI kalau belum ada) saat server start.
set -e
cd "$(dirname "$0")"
if [ -d .git ]; then
  echo "[start] git pull..."
  git pull || echo "[start] git pull gagal / bukan repo — lanjut."
fi
echo "[start] pip install -r requirements.txt..."
pip install -r requirements.txt
export POD_DOWNLOADER_AUTO_INSTALL=1
echo "[start] Menjalankan Pod Downloader di 0.0.0.0:8899 ..."
exec python3 main.py
