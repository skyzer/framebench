#!/usr/bin/env bash
set -euo pipefail

cd "$(dirname "$0")"

echo "=== Procedural Pipeline Video Renderer ==="
mkdir -p out frames

echo "[1/3] Generating frames (240 @ 1280x720)..."
python3 -I generate_frames.py

echo "[2/3] Generating audio (8 s, 48 kHz stereo)..."
python3 -I generate_audio.py

echo "[3/3] Encoding out/final.mp4 ..."
ffmpeg -y \
    -framerate 30 \
    -i frames/frame_%04d.png \
    -i audio.wav \
    -c:v libx264 \
    -pix_fmt yuv420p \
    -c:a aac \
    -b:a 192k \
    -ar 48000 \
    -ac 2 \
    -shortest \
    out/final.mp4

echo ""
echo "=== Done ==="
ls -lh out/final.mp4
