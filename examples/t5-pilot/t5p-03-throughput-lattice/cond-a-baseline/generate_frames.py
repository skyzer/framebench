import numpy as np
from PIL import Image, ImageDraw
from scipy.ndimage import gaussian_filter
import os

# === Constants ===
W, H = 1280, 720
FPS = 30
TOTAL_FRAMES = 240

BG_COLOR        = np.array([18,  22,  28 ], dtype=np.float32) / 255
VIEWPORT_BG     = np.array([22,  28,  38 ], dtype=np.float32) / 255
LANE_COLOR      = np.array([28,  36,  50 ], dtype=np.float32) / 255
LANE_BORDER     = np.array([45,  56,  76 ], dtype=np.float32) / 255
VPORT_BORDER    = np.array([38,  50,  72 ], dtype=np.float32) / 255
NODE_FILL       = np.array([52,  68,  96 ], dtype=np.float32) / 255
NODE_ACCENT     = np.array([88, 132, 198 ], dtype=np.float32) / 255
NODE_GUIDE      = np.array([36,  48,  70 ], dtype=np.float32) / 255

# VIOLET pill:  R=145>100, B=218>160, B-G=218-82=136>45
VIOLET  = (145,  82, 218)
# EMERALD pill: G=188>140, G-R=188-42=146>40, G-B=188-108=80>30
EMERALD = ( 42, 188, 108)

VX0, VX1, VY0, VY1 = 80, 1200, 180, 620
LANE_YS = [280, 400, 520]
LANE_H  = 36
NODE_XS = [295, 530, 765, 1000]
NODE_HW = 22   # half-width of node block

PKT_W, PKT_H = 46, 22
SPACING   = 135   # px between packet centres
BASE_SPD  = 160   # px/s at full speed

PX0, PX1, PY0, PY1 = 70, 500, 45, 125


def speed_factor(t: float) -> float:
    if t < 3.8:
        return 0.3
    elif t < 4.2:
        return 0.3 + (t - 3.8) / 0.4 * 0.7
    else:
        return 1.0


def badge_color(t: float):
    if t <= 3.8:
        return VIOLET
    elif t >= 4.2:
        return EMERALD
    a = (t - 3.8) / 0.4
    return tuple(int(VIOLET[i]*(1-a) + EMERALD[i]*a) for i in range(3))


def badge_label(t: float) -> str:
    if t <= 3.8:
        return "QUEUEING"
    elif t >= 4.2:
        return "STEADY FLOW"
    return "STEADY FLOW" if (t - 3.8) / 0.4 >= 0.5 else "QUEUEING"


PKT_BASE   = np.array([0.12, 0.44, 0.82], dtype=np.float32)
PKT_BRIGHT = np.array([0.42, 0.82, 1.00], dtype=np.float32)
NODE_RADIUS = 42.0   # px proximity for glow


def render_frame(fi: int) -> Image.Image:
    t   = fi / FPS
    sf  = speed_factor(t)
    spd = BASE_SPD * sf

    # Base canvas
    canvas = np.empty((H, W, 3), dtype=np.float32)
    canvas[:] = BG_COLOR

    # Viewport background
    canvas[VY0:VY1, VX0:VX1] = VIEWPORT_BG

    # Viewport border (2px)
    canvas[VY0:VY0+2, VX0:VX1] = VPORT_BORDER
    canvas[VY1-2:VY1, VX0:VX1] = VPORT_BORDER
    canvas[VY0:VY1, VX0:VX0+2] = VPORT_BORDER
    canvas[VY0:VY1, VX1-2:VX1] = VPORT_BORDER

    # Lane strips
    for ly in LANE_YS:
        y0, y1 = ly - LANE_H//2, ly + LANE_H//2
        canvas[y0:y1, VX0:VX1] = LANE_COLOR
        canvas[y0:y0+1, VX0:VX1] = LANE_BORDER
        canvas[y1-1:y1,  VX0:VX1] = LANE_BORDER

    # Node vertical guide lines
    for nx in NODE_XS:
        canvas[VY0:VY1, max(nx-1, VX0):min(nx+2, VX1)] = NODE_GUIDE

    # Node blocks (drawn before packets so packets overlay them visually)
    for nx in NODE_XS:
        for ly in LANE_YS:
            nx0 = max(nx - NODE_HW, VX0);  nx1 = min(nx + NODE_HW, VX1)
            ny0 = max(ly - 20, VY0);       ny1 = min(ly + 20, VY1)
            canvas[ny0:ny1, nx0:nx1] = NODE_FILL
            canvas[ny0:ny0+2, nx0:nx1] = NODE_ACCENT
            canvas[ny1-2:ny1, nx0:nx1] = NODE_ACCENT
            canvas[ny0:ny1, nx0:nx0+2] = NODE_ACCENT
            canvas[ny0:ny1, nx1-2:nx1] = NODE_ACCENT

    # Packets + glow accumulator
    glow = np.zeros((H, W, 3), dtype=np.float32)

    for li, ly in enumerate(LANE_YS):
        offset = li * SPACING / 3.0
        wrap   = SPACING * 12
        for pi in range(-2, 22):
            cx   = VX0 + ((t * spd + pi * SPACING + offset) % wrap) - SPACING * 2
            px0  = int(cx - PKT_W / 2)
            px1  = px0 + PKT_W
            py0  = ly - PKT_H // 2
            py1  = py0 + PKT_H

            if px1 < VX0 or px0 > VX1:
                continue

            dist = min(abs(cx - nx) for nx in NODE_XS)
            ga   = max(0.0, 1.0 - dist / NODE_RADIUS)

            pkt_col = PKT_BASE * (1 - ga * 0.65) + PKT_BRIGHT * (ga * 0.65)

            x0 = max(px0, VX0);  x1 = min(px1, VX1)
            y0 = max(py0, VY0);  y1 = min(py1, VY1)
            if x0 >= x1 or y0 >= y1:
                continue

            canvas[y0:y1, x0:x1] = pkt_col

            if ga > 0.04:
                gx0 = max(x0 - 8, 0);  gx1 = min(x1 + 8, W)
                gy0 = max(y0 - 5, 0);  gy1 = min(y1 + 5, H)
                glow[gy0:gy1, gx0:gx1] += pkt_col * ga * 1.4

    # Blur glow (spatial axes only)
    glow = gaussian_filter(glow, sigma=[8, 8, 0])
    canvas = np.clip(canvas + glow * 0.85, 0, 1)

    # --- PIL layer for text/pill ---
    img  = Image.fromarray((canvas * 255).astype(np.uint8))
    draw = ImageDraw.Draw(img)

    # Status pill
    bc      = badge_color(t)
    pill_r  = (PY1 - PY0) // 2
    draw.rounded_rectangle([PX0, PY0, PX1, PY1], radius=pill_r, fill=bc)

    label   = badge_label(t)
    cw, ch  = 8, 15
    tx = (PX0 + PX1) // 2 - len(label) * cw // 2
    ty = (PY0 + PY1) // 2 - ch // 2
    draw.text((tx, ty), label, fill=(255, 255, 255))

    # Throughput counter
    tpt = int(sf * 924)
    draw.text((VX1 - 240, VY0 + 12), f"TPT: {tpt:4d} pkt/s", fill=(148, 180, 220))

    # Node labels
    for ni, nx in enumerate(NODE_XS):
        draw.text((nx - 10, VY0 + 8), f"N{ni+1}", fill=(115, 152, 205))

    # Panel title
    draw.text((VX0 + 10, VY0 + 8), "PIPELINE MONITOR", fill=(105, 142, 192))

    # Time indicator
    draw.text((W - 110, H - 22), f"t={t:5.2f}s", fill=(55, 68, 90))

    return img


if __name__ == "__main__":
    os.makedirs("frames", exist_ok=True)
    for fi in range(TOTAL_FRAMES):
        render_frame(fi).save(f"frames/frame_{fi:04d}.png")
        if fi % 30 == 0:
            print(f"  frame {fi:03d}/{TOTAL_FRAMES}  t={fi/FPS:.2f}s")
    print("Frames done.")
