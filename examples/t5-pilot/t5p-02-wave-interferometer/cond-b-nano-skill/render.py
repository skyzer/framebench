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
              '/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf']:
        try: return ImageFont.truetype(p, sz)
        except: pass
    return ImageFont.load_default()

BG = (246, 248, 252)
# Center stage bounds
CX0, CX1, CY0, CY1 = 120, 1160, 180, 560
# Emitter positions (fixed)
E1 = np.array([CX0 + (CX1 - CX0) * 0.33, (CY0 + CY1) * 0.5])
E2 = np.array([CX0 + (CX1 - CX0) * 0.67, (CY0 + CY1) * 0.5])

# Precompute distance grids
xs = np.arange(CX0, CX1, dtype=np.float32)
ys = np.arange(CY0, CY1, dtype=np.float32)
XX, YY = np.meshgrid(xs, ys)
R1 = np.sqrt((XX - E1[0])**2 + (YY - E1[1])**2).astype(np.float32)
R2 = np.sqrt((XX - E2[0])**2 + (YY - E2[1])**2).astype(np.float32)
K = 0.045; OMEGA = TAU * 1.2

GREEN_PILL = (22, 163, 74)   # G=163>140, G>R+40(62), G>B+30(104) ✓
RED_PILL   = (220, 38, 38)   # R=220>180, R>G+60(98), R>B+60(98) ✓

def frame(t):
    # --- Interference field ---
    u = float(np.clip((t - 3.8) / 0.4, 0, 1))
    phase_diff = ease(u) * np.pi
    phase = OMEGA * t
    amp = (np.sin(K * R1 - phase) + np.sin(K * R2 - phase + phase_diff)) * 0.5  # [-1,1]
    a01 = (amp * 0.5 + 0.5)  # [0,1]

    # Colorize: constructive=blue-cyan, destructive=orange-red, blend by u
    r_c = (a01 * 40 + 15).astype(np.uint8)
    g_c = (a01 * 90 + 30).astype(np.uint8)
    b_c = (a01 * 180 + 50).astype(np.uint8)
    r_d = (a01 * 200 + 55).astype(np.uint8)
    g_d = (a01 * 40 + 10).astype(np.uint8)
    b_d = (a01 * 60 + 20).astype(np.uint8)
    r_ch = (r_c * (1 - u) + r_d * u).astype(np.uint8)
    g_ch = (g_c * (1 - u) + g_d * u).astype(np.uint8)
    b_ch = (b_c * (1 - u) + b_d * u).astype(np.uint8)
    region = np.stack([r_ch, g_ch, b_ch], axis=2)

    im_arr = np.full((H, W, 3), BG, dtype=np.uint8)
    im_arr[CY0:CY1, CX0:CX1] = region
    im = Image.fromarray(im_arr)
    d = ImageDraw.Draw(im)

    # Stage border
    d.rectangle([CX0-2, CY0-2, CX1+2, CY1+2], outline=(200, 205, 215), width=2)

    # Emitter dots
    for ex, ey in [(int(E1[0]), int(E1[1])), (int(E2[0]), int(E2[1]))]:
        d.ellipse([ex-8, ey-8, ex+8, ey+8], fill=(255, 240, 60), outline=(220,200,0), width=2)

    # Waveform trace
    xw = np.arange(CX0, CX1)
    cy_wave = (CY0 + CY1) // 2
    amp_wave = (CY1 - CY0) * 0.18
    yw = cy_wave + amp_wave * np.sin(TAU * 3 * (xw - CX0) / (CX1 - CX0) - OMEGA * t * 1.5)
    pts = [(int(xw[i]), int(yw[i])) for i in range(0, len(xw), 2)]
    if len(pts) > 1:
        d.line(pts, fill=(255, 250, 100), width=2)

    # --- Mode pill ---
    px0, py0, px1, py1 = 80, 40, 540, 120
    if t <= 3.8:
        pill_col = GREEN_PILL; label = 'CONSTRUCTIVE'
    elif t >= 4.2:
        pill_col = RED_PILL; label = 'DESTRUCTIVE'
    else:
        pu = (t - 3.8) / 0.4
        pill_col = tuple(int(lerp(a, b, ease(pu))) for a, b in zip(GREEN_PILL, RED_PILL))
        label = 'DESTRUCTIVE' if pu > 0.5 else 'CONSTRUCTIVE'
    d.rounded_rectangle([px0, py0, px1, py1], radius=18, fill=pill_col)
    d.text(((px0+px1)//2, (py0+py1)//2), label, fill=(255,255,255), font=font(42), anchor='mm')

    # Phase label
    phase_label = f'Δφ = {ease(u)*180:.0f}°'
    d.text((580, 72), phase_label, fill=(80,90,110), font=font(32), anchor='lm')

    # --- Progress gauge ---
    gx0, gx1, gy0, gy1 = 120, 1160, 610, 660
    d.rounded_rectangle([gx0, gy0, gx1, gy1], radius=12, fill=(215, 220, 232))
    prog = min(t / DUR, 1.0)
    gfx1 = gx0 + int((gx1 - gx0) * prog)
    if gfx1 > gx0 + 24:
        fill_col = RED_PILL if t > 4.0 else GREEN_PILL
        d.rounded_rectangle([gx0, gy0, gfx1, gy1], radius=12, fill=fill_col)
    d.text((gx0, gy0 - 24), 'PHASE PROGRESS', fill=(120,130,150), font=font(20), anchor='la')
    d.text((gx1, gy0 - 24), f'{t:.1f}s / {DUR:.1f}s', fill=(120,130,150), font=font(20), anchor='ra')

    return im

for i in range(N_FRAMES):
    t = i / FPS
    sys.stdout.buffer.write(frame(t).tobytes())
    if (i + 1) % 60 == 0:
        print(f'frame {i+1}/{N_FRAMES}', file=sys.stderr)
