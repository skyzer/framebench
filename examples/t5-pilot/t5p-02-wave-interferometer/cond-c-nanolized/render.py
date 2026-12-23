import numpy as np
from PIL import Image, ImageDraw, ImageFont
import subprocess, wave, os, sys

W, H = 1280, 720
FPS = 30
TOTAL_FRAMES = 240
DURATION = 8.0
SR = 48000

BG_COLOR = (246, 248, 252)
EMERALD = (34, 197, 94)
CRIMSON = (220, 38, 38)

CS_X0, CS_X1 = 120, 1160
CS_Y0, CS_Y1 = 180, 560
HB_X0, HB_X1 = 80, 540
HB_Y0, HB_Y1 = 40, 120
PG_X0, PG_X1 = 120, 1160
PG_Y0, PG_Y1 = 610, 660

EM1 = np.array([CS_X0 + (CS_X1 - CS_X0) * 0.3, CS_Y0 + (CS_Y1 - CS_Y0) * 0.5])
EM2 = np.array([CS_X0 + (CS_X1 - CS_X0) * 0.7, CS_Y0 + (CS_Y1 - CS_Y0) * 0.5])

try:
    FONT = ImageFont.truetype("/System/Library/Fonts/Helvetica.ttc", 36)
    FONT_SM = ImageFont.truetype("/System/Library/Fonts/Helvetica.ttc", 20)
except:
    FONT = FONT_SM = ImageFont.load_default()


def make_interference_field(frame_idx):
    t = frame_idx / FPS
    gx, gy = np.meshgrid(np.arange(CS_X0, CS_X1), np.arange(CS_Y0, CS_Y1))
    r1 = np.sqrt((gx - EM1[0])**2 + (gy - EM1[1])**2)
    r2 = np.sqrt((gx - EM2[0])**2 + (gy - EM2[1])**2)
    if t < 3.8:
        phase_offset = 0.0
    elif t > 4.2:
        phase_offset = np.pi
    else:
        phase_offset = (t - 3.8) / 0.4 * np.pi
    return (np.sin(0.05 * r1 - 2.0 * t) + np.sin(0.05 * r2 - 2.0 * t + phase_offset)) / 2.0


def draw_frame(frame_idx):
    t = frame_idx / FPS
    img = Image.new("RGB", (W, H), BG_COLOR)
    draw = ImageDraw.Draw(img)

    field = make_interference_field(frame_idx)
    r_ch = np.clip((field * 0.5 + 0.5) * 255, 0, 255).astype(np.uint8)
    g_ch = np.clip((0.3 - np.abs(field) * 0.3) * 255, 0, 255).astype(np.uint8)
    b_ch = np.clip((0.5 - field * 0.5) * 255, 0, 255).astype(np.uint8)
    img.paste(Image.fromarray(np.stack([r_ch, g_ch, b_ch], axis=2), "RGB"), (CS_X0, CS_Y0))

    cs_w = CS_X1 - CS_X0
    cs_h = CS_Y1 - CS_Y0
    cy = (CS_Y0 + CS_Y1) // 2
    amp = cs_h // 4
    omega_w = 2.0 * np.pi * 1.5
    pts = [(CS_X0 + px, max(CS_Y0, min(CS_Y1, int(cy + amp * np.sin((px / cs_w) * 4 * np.pi - omega_w * t))))) for px in range(cs_w)]
    draw.line(pts, fill=(255, 255, 255), width=2)

    for em in [EM1, EM2]:
        ex, ey = int(em[0]), int(em[1])
        draw.ellipse([ex-6, ey-6, ex+6, ey+6], fill=(255, 220, 50), outline=(200, 160, 0), width=2)

    draw.rectangle([CS_X0, CS_Y0, CS_X1, CS_Y1], outline=(180, 190, 210), width=2)

    if t <= 3.8:
        pill_color, label = EMERALD, "CONSTRUCTIVE"
    elif t >= 4.2:
        pill_color, label = CRIMSON, "DESTRUCTIVE"
    else:
        frac = (t - 3.8) / 0.4
        pill_color = tuple(int(EMERALD[i] + (CRIMSON[i] - EMERALD[i]) * frac) for i in range(3))
        label = "CONSTRUCTIVE" if frac < 0.5 else "DESTRUCTIVE"

    radius = (HB_Y1 - HB_Y0) // 2
    draw.rounded_rectangle([HB_X0, HB_Y0, HB_X1, HB_Y1], radius=radius, fill=pill_color, outline=(0, 0, 0, 0))
    bbox = draw.textbbox((0, 0), label, font=FONT)
    tx = HB_X0 + ((HB_X1 - HB_X0) - (bbox[2] - bbox[0])) // 2
    ty = HB_Y0 + ((HB_Y1 - HB_Y0) - (bbox[3] - bbox[1])) // 2
    draw.text((tx, ty), label, fill=(255, 255, 255), font=FONT)

    draw.rounded_rectangle([PG_X0, PG_Y0, PG_X1, PG_Y1], radius=10, fill=(220, 225, 235))
    filled_x = PG_X0 + int((PG_X1 - PG_X0) * t / DURATION)
    if filled_x > PG_X0:
        draw.rounded_rectangle([PG_X0, PG_Y0, filled_x, PG_Y1], radius=10, fill=EMERALD if t <= 4.0 else CRIMSON)
    draw.rounded_rectangle([PG_X0, PG_Y0, PG_X1, PG_Y1], radius=10, outline=(160, 170, 190), width=2)
    draw.text((PG_X0, PG_Y1 + 5), f"Phase: {t:.2f}s / {DURATION:.1f}s", fill=(100, 110, 130), font=FONT_SM)

    draw.rectangle([4, 4, W-5, H-5], outline=(210, 215, 225), width=3)
    return img


def generate_audio():
    t = np.linspace(0, DURATION, SR * 8, endpoint=False)
    base = sum(np.sin(2 * np.pi * f * t) for f in [220.0, 330.0, 440.0]) / 3
    swell_env = np.exp(-0.5 * ((t - 4.0) / 1.5) ** 2)
    swell = sum(np.sin(2 * np.pi * f * t) for f in [660.0, 880.0, 1100.0]) / 3 * swell_env * 0.6
    audio = base * 0.35 + swell
    audio *= 10 ** (-0.5 / 20) / np.max(np.abs(audio))
    stereo = np.stack([audio * 0.9, audio], axis=1)
    return (stereo * 32767).astype(np.int16)


def main():
    os.makedirs("out/frames", exist_ok=True)
    print(f"Rendering {TOTAL_FRAMES} frames...")
    for i in range(TOTAL_FRAMES):
        draw_frame(i).save(f"out/frames/frame_{i:04d}.png")
        if i % 30 == 0:
            print(f"  Frame {i}/{TOTAL_FRAMES}")

    print("Generating audio...")
    with wave.open("out/audio.wav", 'w') as wf:
        wf.setnchannels(2); wf.setsampwidth(2); wf.setframerate(SR)
        wf.writeframes(generate_audio().tobytes())

    print("Encoding video...")
    r = subprocess.run(["ffmpeg", "-y", "-framerate", str(FPS), "-i", "out/frames/frame_%04d.png",
        "-i", "out/audio.wav", "-c:v", "libx264", "-pix_fmt", "yuv420p",
        "-c:a", "aac", "-ar", str(SR), "-t", str(DURATION), "-shortest", "out/final.mp4"],
        capture_output=True, text=True)
    if r.returncode != 0:
        print(r.stderr[-2000:]); sys.exit(1)
    print("Done! out/final.mp4 created.")


if __name__ == "__main__":
    main()
