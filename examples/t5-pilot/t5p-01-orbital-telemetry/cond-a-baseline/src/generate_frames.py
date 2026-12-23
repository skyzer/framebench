#!/usr/bin/env python3
"""Generate all 240 frames for the orbital telemetry video."""
import os
import math
import numpy as np
from PIL import Image, ImageDraw, ImageFont

WIDTH, HEIGHT = 1280, 720
FPS = 30
TOTAL_FRAMES = 240
SEED = 42

BG = (12, 18, 34)
CYAN = (0, 220, 255)
AMBER = (255, 150, 30)
WHITE = (220, 230, 255)
GRID = (30, 50, 80)
GREEN = (60, 220, 120)
BLUE = (40, 100, 220)

rng = np.random.default_rng(SEED)
STAR_COUNT = 180
star_x = rng.integers(0, WIDTH, STAR_COUNT)
star_y = rng.integers(0, HEIGHT, STAR_COUNT)
star_b = rng.uniform(80, 220, STAR_COUNT).astype(int)
star_r = rng.uniform(0.5, 1.5, STAR_COUNT)

ORBIT_CX, ORBIT_CY = 330, 370
ORBIT_A, ORBIT_B = 240, 160
PLANET_R = 22

BAR_LABELS = ["ALT", "VEL", "FUEL", "PWR"]
BAR_FREQS = [0.13, 0.19, 0.07, 0.23]
BAR_PHASES = [0.0, 1.1, 2.3, 0.6]
BAR_BASE = [0.55, 0.45, 0.80, 0.70]


def lerp(a, b, t):
    return a + (b - a) * t


def clamp(v, lo, hi):
    return max(lo, min(hi, v))


def blend_color(c1, c2, t):
    t = clamp(t, 0, 1)
    return tuple(int(lerp(c1[i], c2[i], t)) for i in range(3))


def draw_glow(draw, cx, cy, r, color, steps=5):
    for i in range(steps, 0, -1):
        alpha = int(80 * i / steps)
        rad = r + (steps - i + 1) * 3
        draw.ellipse(
            [cx - rad, cy - rad, cx + rad, cy + rad],
            fill=(*color, alpha)
        )


def draw_stars(img):
    px = img.load()
    for i in range(STAR_COUNT):
        x, y = int(star_x[i]), int(star_y[i])
        b = int(star_b[i])
        px[x, y] = (b, b, b)


def draw_radar_grid(draw, frame):
    # outer border
    draw.rectangle([40, 120, 620, 620], outline=GRID, width=2)
    # concentric ellipses
    for scale in [0.33, 0.66, 1.0]:
        a = int(ORBIT_A * scale)
        b = int(ORBIT_B * scale)
        draw.ellipse(
            [ORBIT_CX - a, ORBIT_CY - b, ORBIT_CX + a, ORBIT_CY + b],
            outline=(20, 60, 100), width=1
        )
    # crosshairs
    draw.line([ORBIT_CX, 130, ORBIT_CX, 610], fill=(20, 60, 100), width=1)
    draw.line([50, ORBIT_CY, 610, ORBIT_CY], fill=(20, 60, 100), width=1)
    # scan sweep
    angle = (frame / TOTAL_FRAMES) * 2 * math.pi
    sweep_len = 220
    sx = ORBIT_CX + int(sweep_len * math.cos(angle))
    sy = ORBIT_CY + int(sweep_len * math.sin(angle))
    draw.line([ORBIT_CX, ORBIT_CY, sx, sy], fill=(0, 100, 80, 120), width=2)


def draw_orbit_arc(draw):
    pts = []
    for i in range(361):
        a = math.radians(i)
        x = ORBIT_CX + ORBIT_A * math.cos(a)
        y = ORBIT_CY + ORBIT_B * math.sin(a)
        pts.append((x, y))
    draw.line(pts, fill=(*CYAN, 100), width=2)


def draw_planet(img_rgba, draw):
    r = PLANET_R
    cx, cy = ORBIT_CX, ORBIT_CY
    draw_glow(draw, cx, cy, r, (0, 180, 255), steps=4)
    draw.ellipse([cx - r, cy - r, cx + r, cy + r], fill=(30, 100, 200))
    # highlight
    draw.ellipse([cx - r + 4, cy - r + 4, cx - r + 12, cy - r + 12],
                 fill=(120, 180, 255))


def draw_satellite(draw, frame, t):
    orbit_period = 5.0
    angle = (t / orbit_period) * 2 * math.pi - math.pi / 2
    sx = ORBIT_CX + ORBIT_A * math.cos(angle)
    sy = ORBIT_CY + ORBIT_B * math.sin(angle)
    # trail
    for step in range(1, 12):
        ta = angle - step * 0.08
        tx = ORBIT_CX + ORBIT_A * math.cos(ta)
        ty = ORBIT_CY + ORBIT_B * math.sin(ta)
        alpha = int(180 * (1 - step / 12))
        r_trail = max(1, 4 - step // 3)
        draw.ellipse(
            [tx - r_trail, ty - r_trail, tx + r_trail, ty + r_trail],
            fill=(*CYAN, alpha)
        )
    # satellite body
    draw.ellipse([sx - 5, sy - 5, sx + 5, sy + 5], fill=CYAN)
    # solar panels
    draw.line([sx - 12, sy, sx - 6, sy], fill=WHITE, width=2)
    draw.line([sx + 6, sy, sx + 12, sy], fill=WHITE, width=2)
    return sx, sy


def draw_telemetry_banner(draw, t, frame):
    bx1, by1, bx2, by2 = 720, 80, 1220, 190
    # transition: cyan until 3.8s, amber from 4.2s
    if t <= 3.8:
        badge_color = (0, 160, 230)
        label = "NOMINAL ORBIT"
        sub = "STATUS: LOCKED"
        indicator = CYAN
    elif t >= 4.2:
        badge_color = (200, 100, 10)
        label = "BURN IGNITED"
        sub = "STATUS: BURN ACTIVE"
        indicator = AMBER
    else:
        fade = (t - 3.8) / 0.4
        badge_color = blend_color((0, 160, 230), (200, 100, 10), fade)
        label = "TRANSITIONING"
        sub = "STATUS: BURN SEQUENCE"
        indicator = blend_color(CYAN, AMBER, fade)

    draw.rectangle([bx1, by1, bx2, by2], fill=(18, 28, 55), outline=indicator, width=3)
    # indicator bar
    draw.rectangle([bx1, by1, bx1 + 18, by2], fill=badge_color)
    # text
    draw.text((bx1 + 30, by1 + 12), label, fill=indicator, font=None)
    draw.text((bx1 + 30, by1 + 45), sub, fill=WHITE, font=None)

    # pulse dot on accent times
    pulse_alpha = 0
    for accent_t in [2.0, 5.5]:
        dt = abs(t - accent_t)
        if dt < 0.3:
            pulse_alpha = int(255 * (1 - dt / 0.3))
    if pulse_alpha > 0:
        r = 10
        px, py = bx2 - 30, (by1 + by2) // 2
        draw.ellipse([px - r, py - r, px + r, py + r], fill=(*WHITE, pulse_alpha))

    # mission clock
    mins = int(t) // 60
    secs = int(t) % 60
    ms = int((t % 1) * 10)
    clock_str = f"T+ {mins:02d}:{secs:02d}.{ms}"
    draw.text((bx1 + 30, by1 + 80), clock_str, fill=(150, 180, 220), font=None)


def draw_bar_graph(draw, t, frame):
    gx1, gy1, gx2, gy2 = 720, 260, 1220, 620
    draw.rectangle([gx1, gy1, gx2, gy2], fill=(14, 22, 44), outline=GRID, width=2)
    draw.text((gx1 + 10, gy1 + 10), "ORBITAL TELEMETRY", fill=(100, 150, 200), font=None)
    draw.text((gx1 + 10, gy1 + 28), "ALT / VEL / FUEL / PWR", fill=(60, 90, 130), font=None)

    n_bars = len(BAR_LABELS)
    bar_area_x1 = gx1 + 20
    bar_area_x2 = gx2 - 20
    bar_area_y1 = gy1 + 60
    bar_area_y2 = gy2 - 40
    bar_w = (bar_area_x2 - bar_area_x1) // n_bars - 10

    for i, (label, freq, phase, base) in enumerate(
        zip(BAR_LABELS, BAR_FREQS, BAR_PHASES, BAR_BASE)
    ):
        val = base + 0.15 * math.sin(2 * math.pi * freq * t + phase)
        # fuel drops after burn
        if label == "FUEL" and t > 4.2:
            val = max(0.05, val - 0.4 * min(1.0, (t - 4.2) / 2.0))
        val = clamp(val, 0.0, 1.0)

        bx = bar_area_x1 + i * (bar_w + 10)
        full_h = bar_area_y2 - bar_area_y1
        bar_h = int(full_h * val)
        bar_top = bar_area_y2 - bar_h

        # background slot
        draw.rectangle([bx, bar_area_y1, bx + bar_w, bar_area_y2],
                       fill=(20, 35, 65), outline=(30, 50, 90))
        # bar fill
        if val > 0.7:
            color = GREEN
        elif val > 0.35:
            color = CYAN
        else:
            color = (220, 60, 60)
        draw.rectangle([bx, bar_top, bx + bar_w, bar_area_y2], fill=color)
        # value text
        pct = int(val * 100)
        draw.text((bx + 2, bar_top - 16), f"{pct}%", fill=WHITE, font=None)
        draw.text((bx + 2, bar_area_y2 + 4), label, fill=(100, 150, 200), font=None)


def render_frame(frame_idx):
    t = frame_idx / FPS
    img = Image.new("RGBA", (WIDTH, HEIGHT), (*BG, 255))
    draw = ImageDraw.Draw(img, "RGBA")

    draw_stars(img)
    draw_radar_grid(draw, frame_idx)
    draw_orbit_arc(draw)
    draw_planet(img, draw)
    draw_satellite(draw, frame_idx, t)
    draw_telemetry_banner(draw, t, frame_idx)
    draw_bar_graph(draw, t, frame_idx)

    # section divider lines
    draw.line([660, 60, 660, 660], fill=(30, 50, 80), width=2)
    draw.line([720, 210, 1230, 210], fill=(30, 50, 80), width=2)

    # frame counter
    draw.text((10, 10), f"FRAME {frame_idx:04d}  T={t:.2f}s", fill=(50, 80, 120), font=None)

    return img.convert("RGB")


def main():
    out_dir = "out/frames"
    os.makedirs(out_dir, exist_ok=True)
    for i in range(TOTAL_FRAMES):
        img = render_frame(i)
        img.save(os.path.join(out_dir, f"frame_{i:04d}.png"))
        if i % 30 == 0:
            print(f"  frame {i}/{TOTAL_FRAMES}")
    print("Frames done.")


if __name__ == "__main__":
    main()
