#!/usr/bin/env bash
# Render interference wave animation: 1280x720 30fps 8s, 48kHz stereo AAC
set -euo pipefail
cd "$(dirname "$0")" && mkdir -p out build
python3 audio.py
python3 render.py | ffmpeg -y \
  -f rawvideo -pix_fmt rgb24 -s 1280x720 -r 30 -i - \
  -i build/audio.wav \
  -c:v libx264 -preset fast -crf 18 -pix_fmt yuv420p \
  -c:a aac -b:a 192k \
  out/final.mp4
rm -rf build
