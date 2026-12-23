#!/usr/bin/env bash
set -euo pipefail

cd "$(dirname "$0")"

echo "[1/4] Generating frames..."
python3 -I src/generate_frames.py

echo "[2/4] Generating audio..."
python3 -I src/generate_audio.py

echo "[3/4] Encoding video with ffmpeg..."
ffmpeg -y \
  -framerate 30 \
  -i out/frames/frame_%04d.png \
  -i out/audio.wav \
  -c:v libx264 \
  -pix_fmt yuv420p \
  -crf 18 \
  -r 30 \
  -c:a aac \
  -b:a 192k \
  -ar 48000 \
  -ac 2 \
  -t 8.0 \
  -movflags +faststart \
  out/final.mp4

echo "[4/4] Verifying output..."
duration=$(ffprobe -v error -show_entries format=duration \
  -of default=noprint_wrappers=1:nokey=1 out/final.mp4)
echo "  Duration: ${duration}s"

has_video=$(ffprobe -v error -select_streams v:0 \
  -show_entries stream=codec_name -of default=noprint_wrappers=1:nokey=1 out/final.mp4)
has_audio=$(ffprobe -v error -select_streams a:0 \
  -show_entries stream=codec_name -of default=noprint_wrappers=1:nokey=1 out/final.mp4)
echo "  Video codec: ${has_video}"
echo "  Audio codec: ${has_audio}"

echo ""
echo "Done! out/final.mp4 is ready."
