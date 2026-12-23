import numpy as np
from PIL import Image, ImageDraw, ImageFont
import subprocess
import struct
import wave
import os
import sys

# --- Constants ---
W, H = 1280, 720
FPS = 30
TOTAL_FRAMES = 240
DURATION = 8.0
SR = 48000
TOTAL_SAMPLES = SR * 8

BG_COLOR = (246, 248, 252)
EMERALD = (34, 197, 94)
CRIMSON = (220, 38, 38)

# Center stage bounds
CS_X0, CS_X1 = 120, 1160
CS_Y0, CS_Y1 = 180, 560

# Header bar bounds
HB_X0, HB_X1 = 80, 540
HB_Y0, HB_Y1 = 40, 120

# Progress gauge bounds
PG_X0, PG_X1 = 120, 1160
PG_Y0, PG_Y1 = 610, 660

rng = np.random.default_rng(42)

# Emitter positions (fixed)
EM1 = np.array([CS_X0 + (CS_X1 - CS_X0) * 0.3, CS_Y0 + (CS_Y1 - CS_Y0) * 0.5])
EM2 = np.array([CS_X0 + (CS_X1 - CS_X0) * 0.7, CS_Y0 + (CS_Y1 - CS_Y0) * 0.5])


def make_interference_field(frame_idx):
    t = frame_idx / FPS
    # Grid over center stage
    xs = np.arange(CS_X0, CS_X1)
    ys = np.arange(CS_Y0, CS_Y1)
    gx, gy = np.meshgrid(xs, ys)

    # Distance from each emitter
    r1 = np.sqrt((gx - EM1[0])**2 + (gy - EM1[1])**2)
    r2 = np.sqrt((gx - EM2[0])**2 + (gy - EM2[1])**2)

    k = 0.05  # wave number
    omega = 2.0  # angular freq (rad/s)

    # Wave phase transition: at t=4.0s switch phase of emitter2 by pi
    if t < 3.8:
        phase_offset = 0.0
    elif t > 4.2:
        phase_offset = np.pi
    else:
        alpha = (t - 3.8) / 0.4
        phase_offset = alpha * np.pi

    w1 = np.sin(k * r1 - omega * t)
    w2 = np.sin(k * r2 - omega * t + phase_offset)
    field = (w1 + w2) / 2.0  # range [-1, 1]
    return field


def draw_frame(frame_idx):
    t = frame_idx / FPS
    img = Image.new("RGB", (W, H), BG_COLOR)
    draw = ImageDraw.Draw(img)

    # --- Center stage interference field ---
    field = make_interference_field(frame_idx)
    cs_w = CS_X1 - CS_X0
    cs_h = CS_Y1 - CS_Y0

    # Map field [-1, 1] to color
    # Use a blue-orange colormap
    r_ch = np.clip((field * 0.5 + 0.5) * 255, 0, 255).astype(np.uint8)
    g_ch = np.clip((0.3 - np.abs(field) * 0.3) * 255, 0, 255).astype(np.uint8)
    b_ch = np.clip((0.5 - field * 0.5) * 255, 0, 255).astype(np.uint8)

    field_rgb = np.stack([r_ch, g_ch, b_ch], axis=2)
    field_img = Image.fromarray(field_rgb, "RGB")
    img.paste(field_img, (CS_X0, CS_Y0))

    # --- Waveform trace overlay ---
    # Horizontal sine wave across center stage
    omega_w = 2.0 * np.pi * 1.5  # 1.5 Hz oscillation
    amp = (cs_h // 4)
    cy = (CS_Y0 + CS_Y1) // 2

    pts = []
    for px in range(cs_w):
        x = CS_X0 + px
        phase = (px / cs_w) * 4 * np.pi - omega_w * t
        y = int(cy + amp * np.sin(phase))
        y = max(CS_Y0, min(CS_Y1, y))
        pts.append((x, y))

    draw.line(pts, fill=(255, 255, 255), width=2)

    # Emitter dots
    for em in [EM1, EM2]:
        ex, ey = int(em[0]), int(em[1])
        draw.ellipse([ex-6, ey-6, ex+6, ey+6], fill=(255, 220, 50), outline=(200, 160, 0), width=2)

    # Center stage border
    draw.rectangle([CS_X0, CS_Y0, CS_X1, CS_Y1], outline=(180, 190, 210), width=2)

    # --- Header bar mode pill ---
    if t <= 3.8:
        pill_color = EMERALD
        label = "CONSTRUCTIVE"
        alpha = 1.0
    elif t >= 4.2:
        pill_color = CRIMSON
        label = "DESTRUCTIVE"
        alpha = 1.0
    else:
        # Transition blend
        frac = (t - 3.8) / 0.4
        pill_color = (
            int(EMERALD[0] + (CRIMSON[0] - EMERALD[0]) * frac),
            int(EMERALD[1] + (CRIMSON[1] - EMERALD[1]) * frac),
            int(EMERALD[2] + (CRIMSON[2] - EMERALD[2]) * frac),
        )
        label = "CONSTRUCTIVE" if frac < 0.5 else "DESTRUCTIVE"

    pill_x0, pill_y0 = HB_X0, HB_Y0
    pill_x1, pill_y1 = HB_X1, HB_Y1
    radius = (pill_y1 - pill_y0) // 2

    # Draw rounded pill
    draw.rounded_rectangle([pill_x0, pill_y0, pill_x1, pill_y1], radius=radius,
                           fill=pill_color, outline=(0, 0, 0, 0))

    # Label text
    try:
        font = ImageFont.truetype("/System/Library/Fonts/Helvetica.ttc", 36)
    except:
        font = ImageFont.load_default()

    bbox = draw.textbbox((0, 0), label, font=font)
    tw = bbox[2] - bbox[0]
    th = bbox[3] - bbox[1]
    tx = pill_x0 + ((pill_x1 - pill_x0) - tw) // 2
    ty = pill_y0 + ((pill_y1 - pill_y0) - th) // 2
    draw.text((tx, ty), label, fill=(255, 255, 255), font=font)

    # --- Phase progress gauge ---
    gauge_bg = (220, 225, 235)
    draw.rounded_rectangle([PG_X0, PG_Y0, PG_X1, PG_Y1], radius=10, fill=gauge_bg)

    progress = t / DURATION
    filled_x = PG_X0 + int((PG_X1 - PG_X0) * progress)
    if filled_x > PG_X0:
        gauge_color = EMERALD if t <= 4.0 else CRIMSON
        draw.rounded_rectangle([PG_X0, PG_Y0, filled_x, PG_Y1], radius=10, fill=gauge_color)

    draw.rounded_rectangle([PG_X0, PG_Y0, PG_X1, PG_Y1], radius=10, outline=(160, 170, 190), width=2)

    # Gauge label
    try:
        small_font = ImageFont.truetype("/System/Library/Fonts/Helvetica.ttc", 20)
    except:
        small_font = ImageFont.load_default()
    draw.text((PG_X0, PG_Y1 + 5), f"Phase: {t:.2f}s / {DURATION:.1f}s", fill=(100, 110, 130), font=small_font)

    # Canvas border
    draw.rectangle([4, 4, W-5, H-5], outline=(210, 215, 225), width=3)

    return img


def generate_audio():
    t = np.linspace(0, DURATION, TOTAL_SAMPLES, endpoint=False)

    # Base chord: frequencies 220, 330, 440 Hz
    freqs = [220.0, 330.0, 440.0]
    base = sum(np.sin(2 * np.pi * f * t) for f in freqs) / len(freqs)

    # Harmonic swell at t=4.0s
    swell_center = 4.0
    swell_width = 1.5
    swell_env = np.exp(-0.5 * ((t - swell_center) / swell_width) ** 2)
    swell_freqs = [660.0, 880.0, 1100.0]
    swell = sum(np.sin(2 * np.pi * f * t) for f in swell_freqs) / len(swell_freqs)
    swell *= swell_env * 0.6

    # Combine
    audio = base * 0.35 + swell

    # Normalize to peak <= -0.5 dBFS
    peak_lin = 10 ** (-0.5 / 20)
    current_peak = np.max(np.abs(audio))
    if current_peak > 0:
        audio = audio * (peak_lin / current_peak)

    # Check RMS
    rms = np.sqrt(np.mean(audio**2))
    rms_db = 20 * np.log10(rms + 1e-12)
    print(f"Audio RMS: {rms_db:.1f} dBFS, Peak: {20*np.log10(np.max(np.abs(audio))+1e-12):.1f} dBFS")

    # Stereo (slight pan for interest)
    left = audio * 0.9
    right = audio * 1.0
    stereo = np.stack([left, right], axis=1)

    # Convert to int16
    stereo_int = (stereo * 32767).astype(np.int16)
    return stereo_int


def write_wav(path, data):
    with wave.open(path, 'w') as wf:
        wf.setnchannels(2)
        wf.setsampwidth(2)
        wf.setframerate(SR)
        wf.writeframes(data.tobytes())


def main():
    os.makedirs("out", exist_ok=True)
    frames_dir = "out/frames"
    os.makedirs(frames_dir, exist_ok=True)

    print(f"Rendering {TOTAL_FRAMES} frames...")
    for i in range(TOTAL_FRAMES):
        frame = draw_frame(i)
        frame.save(f"{frames_dir}/frame_{i:04d}.png")
        if i % 30 == 0:
            print(f"  Frame {i}/{TOTAL_FRAMES}")

    print("Generating audio...")
    audio_data = generate_audio()
    write_wav("out/audio.wav", audio_data)

    print("Encoding video with ffmpeg...")
    cmd = [
        "ffmpeg", "-y",
        "-framerate", str(FPS),
        "-i", f"{frames_dir}/frame_%04d.png",
        "-i", "out/audio.wav",
        "-c:v", "libx264",
        "-pix_fmt", "yuv420p",
        "-c:a", "aac",
        "-ar", str(SR),
        "-t", str(DURATION),
        "-shortest",
        "out/final.mp4"
    ]
    result = subprocess.run(cmd, capture_output=True, text=True)
    if result.returncode != 0:
        print("ffmpeg stderr:", result.stderr[-2000:])
        sys.exit(1)

    print("Done! out/final.mp4 created.")

    # Verify
    probe = subprocess.run(
        ["ffprobe", "-v", "quiet", "-print_format", "json", "-show_streams", "out/final.mp4"],
        capture_output=True, text=True
    )
    print("Probe:", probe.stdout[:500])


if __name__ == "__main__":
    main()
