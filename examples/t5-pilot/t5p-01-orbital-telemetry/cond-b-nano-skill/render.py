import sys, functools, numpy as np
from PIL import Image, ImageDraw, ImageFont

W, H, FPS, DUR = 1280, 720, 30, 8.0
N_FRAMES = int(round(DUR * FPS))
TAU = 2 * np.pi
ease = lambda x: x * x * (3 - 2 * x)
lerp = lambda a, b, u: a + (b - a) * u

@functools.lru_cache(None)
def font(sz):
    for p in ['/System/Library/Fonts/Supplemental/Arial Bold.ttf',
              '/System/Library/Fonts/Supplemental/Arial.ttf',
              '/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf']:
        try: return ImageFont.truetype(p, sz)
        except: pass
    return ImageFont.load_default()

BG = (12, 18, 34)
CYAN = (0, 220, 255)
AMBER = (255, 150, 30)
OX, OY = 330, 370
RX, RY = 185, 128
PERIOD = 5.0  # satellite orbit period

def glow(d, cx, cy, r, col, layers=5):
    for i in range(layers, 0, -1):
        f = i / layers
        rr = r + (layers - i + 1) * 5
        c = tuple(int(cc * f * 0.6) for cc in col)
        d.ellipse([cx-rr, cy-rr, cx+rr, cy+rr], fill=c)

def draw_orbital(im, d, t):
    # border
    d.rectangle([40, 120, 620, 620], outline=(30, 60, 110), width=2)
    d.text((55, 128), 'ORBITAL TRACK', fill=(0, 150, 200), font=font(18))

    # orbit ellipse
    d.ellipse([OX-RX, OY-RY, OX+RX, OY+RY], outline=(0, 90, 160), width=2)

    # planet glow + body
    glow(d, OX, OY, 22, (0, 160, 255))
    d.ellipse([OX-22, OY-22, OX+22, OY+22], fill=(0, 170, 220))
    d.ellipse([OX-14, OY-14, OX+14, OY+14], fill=(30, 200, 255))

    # satellite trail
    for i in range(18, 0, -1):
        ta = TAU * (t - i * 0.04) / PERIOD
        tx = OX + RX * np.cos(ta); ty = OY + RY * np.sin(ta)
        f = (18 - i) / 18
        c = tuple(int(cc * f * 0.5) for cc in CYAN)
        r2 = max(1, int(4 * f))
        d.ellipse([tx-r2, ty-r2, tx+r2, ty+r2], fill=c)

    # satellite
    angle = TAU * t / PERIOD
    sx = OX + RX * np.cos(angle); sy = OY + RY * np.sin(angle)
    glow(d, int(sx), int(sy), 9, CYAN)
    d.ellipse([sx-9, sy-9, sx+9, sy+9], fill=CYAN)
    d.ellipse([sx-5, sy-5, sx+5, sy+5], fill=(200, 255, 255))

    # ground station beam (blinking at 2Hz)
    if int(t * 2) % 2 == 0:
        gx, gy = 100, 560
        d.line([gx, gy, int(sx), int(sy)], fill=(0, 100, 180), width=1)
        d.ellipse([gx-5, gy-5, gx+5, gy+5], fill=(0, 180, 255))

    # time tag
    d.text((450, 590), f'T+{t:05.2f}s', fill=(0, 160, 200), font=font(16))

def banner_color(t):
    if t <= 3.8: return CYAN, (0, 35, 75)
    if t >= 4.2: return AMBER, (65, 28, 0)
    u = ease((t - 3.8) / 0.4)
    fg = tuple(int(lerp(a, b, u)) for a, b in zip(CYAN, AMBER))
    bg = tuple(int(lerp(a, b, u)) for a, b in zip((0, 35, 75), (65, 28, 0)))
    return fg, bg

def draw_banner(d, t):
    fg, bg = banner_color(t)
    d.rectangle([720, 80, 1220, 190], fill=bg, outline=fg, width=3)
    label = 'ORBITAL CRUISE' if t <= 3.8 else ('BURN IGNITION' if t >= 4.2 else 'BURN SEQUENCE...')
    d.text((745, 92), 'MISSION STATUS', fill=fg, font=font(20))
    d.text((745, 125), label, fill=(240, 245, 255), font=font(34))
    dot_x, dot_y = 1192, 135
    pulse = 0.5 + 0.5 * np.sin(TAU * 2 * t)  # 2Hz blink
    dot_r = int(12 + 4 * pulse)
    dc = tuple(int(cc * (0.7 + 0.3 * pulse)) for cc in fg)
    d.ellipse([dot_x-dot_r, dot_y-dot_r, dot_x+dot_r, dot_y+dot_r], fill=dc)

BARS = [
    ('ALTITUDE  km', (0, 200, 255),  lambda t: 0.28 + 0.60 * (t / DUR)),
    ('VELOCITY m/s', (80, 255, 150), lambda t: 0.55 + 0.35 * (0.5 + 0.5 * np.sin(TAU * t / 5.0))),
    ('FUEL      %',  (255, 200, 0),  lambda t: max(0.02, 1 - 0.095 * t)),
    ('COMMS    dBm', (200, 100, 255),lambda t: 0.65 + 0.30 * (0.5 + 0.5 * np.sin(TAU * t / 2.3))),
]
BX0, BX1 = 740, 1200
BY0, BH, GAP = 310, 58, 18

def draw_bars(d, t):
    d.rectangle([720, 260, 1220, 620], outline=(30, 60, 110), width=2)
    d.text((740, 270), 'TELEMETRY DATA', fill=(140, 175, 220), font=font(22))
    for i, (label, col, fn) in enumerate(BARS):
        v = float(np.clip(fn(t), 0, 1))
        y0 = BY0 + i * (BH + GAP); y1 = y0 + BH
        d.rectangle([BX0, y0, BX1, y1], fill=(18, 28, 48))
        fw = int((BX1 - BX0) * v)
        if fw > 0: d.rectangle([BX0, y0, BX0 + fw, y1], fill=col)
        d.text((BX0 + 6, y0 + 6), label, fill=(220, 230, 245), font=font(18))
        pct = f'{int(v * 100):3d}%'
        txt_x = BX0 + max(fw + 4, 6)
        txt_col = (0, 0, 0) if fw > 60 else (200, 210, 220)
        if fw > 80:
            d.text((BX0 + fw - 52, y0 + 20), pct, fill=(10, 10, 10), font=font(18))
        else:
            d.text((BX0 + fw + 4, y0 + 20), pct, fill=(200, 210, 220), font=font(18))

def frame(t):
    im = Image.new('RGB', (W, H), BG)
    d = ImageDraw.Draw(im)
    draw_orbital(im, d, t)
    draw_banner(d, t)
    draw_bars(d, t)
    return im

for i in range(N_FRAMES):
    sys.stdout.buffer.write(frame(i / FPS).tobytes())
    if (i + 1) % 180 == 0: print(f'frame {i+1}/{N_FRAMES}', file=sys.stderr)
