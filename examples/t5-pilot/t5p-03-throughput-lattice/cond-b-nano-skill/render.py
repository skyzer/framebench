import sys, os, functools, numpy as np
from PIL import Image, ImageDraw, ImageFont

W, H, FPS, DUR = 1280, 720, 30, 8.0
N_FRAMES = int(round(DUR * FPS))
rng = np.random.default_rng(7)
ease = lambda x: x*x*(3-2*x)
lerp = lambda a, b, u: a + (b-a)*u

@functools.lru_cache(None)
def fnt(sz):
    for p in ['/System/Library/Fonts/Supplemental/Arial Bold.ttf',
              '/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf',
              '/Library/Fonts/Arial Bold.ttf',
              '/System/Library/Fonts/Helvetica.ttc']:
        if os.path.exists(p): return ImageFont.truetype(p, sz)
    return ImageFont.load_default()

BG = (18, 22, 28)
LANE_Y = [290, 400, 510]
NODE_X = [304, 528, 752, 976]
VX = 200.0

N_P = 24
p_lane = rng.integers(0, 3, N_P)
p_t0 = rng.uniform(-3.0, 5.5, N_P)
p_ci = rng.integers(0, 3, N_P)
PKT_C = [(0, 215, 255), (255, 195, 0), (190, 80, 255)]

# VIOLET: R=140>100, B=225>160, B-G=170>45
# GREEN:  G=185>140, G-R=147>40, G-B=137>30
PILL_V = (140, 55, 225)
PILL_G = (38, 185, 48)

def pill_col(t):
    if t <= 3.8: return PILL_V
    if t >= 4.2: return PILL_G
    u = ease((t - 3.8) / 0.4)
    return tuple(int(lerp(a, b, u)) for a, b in zip(PILL_V, PILL_G))

def pkt_x(i, t): return 80 + VX * (t - p_t0[i])

def draw_node(dg, nx, ny, pulse):
    r = int(26 + 8 * pulse)
    a_glow = int(30 + 50 * pulse)
    dg.ellipse([nx-r-12, ny-r-12, nx+r+12, ny+r+12], fill=(55, 115, 215, a_glow))
    pts = [(nx, ny-r), (nx+r, ny), (nx, ny+r), (nx-r, ny)]
    dg.polygon(pts, fill=(85, 145, 230, 185))
    r2 = max(7, r // 3)
    pts2 = [(nx, ny-r2), (nx+r2, ny), (nx, ny+r2), (nx-r2, ny)]
    dg.polygon(pts2, fill=(210, 235, 255, 255))

def draw_pkt(dg, cx, cy, col):
    pw, ph = 44, 18
    for exp, a in [(11, 18), (6, 42), (3, 95)]:
        dg.rounded_rectangle([cx-pw//2-exp, cy-ph//2-exp, cx+pw//2+exp, cy+ph//2+exp],
                              radius=4, fill=(*col, a))
    dg.rounded_rectangle([cx-pw//2, cy-ph//2, cx+pw//2, cy+ph//2],
                          radius=4, fill=(*col, 245))

def frame(t):
    im = Image.new('RGBA', (W, H), (*BG, 255))
    db = ImageDraw.Draw(im)

    # Viewport border
    db.rectangle([78, 178, 1202, 622], outline=(38, 52, 72), width=2)

    # Lane tracks + scrolling belt ticks
    belt_off = int(t * VX) % 28
    for ly in LANE_Y:
        db.rectangle([80, ly-11, 1200, ly+11], fill=(24, 32, 44))
        db.line([(80, ly-11), (1200, ly-11)], fill=(40, 58, 80), width=1)
        db.line([(80, ly+11), (1200, ly+11)], fill=(40, 58, 80), width=1)
        for k in range(42):
            x = 80 + (k * 28 + belt_off) % 1120
            if 84 <= x <= 1196:
                db.line([(x, ly-6), (x+9, ly-6)], fill=(34, 50, 68), width=1)

    # Glow layer for nodes and packets
    gl = Image.new('RGBA', (W, H), (0, 0, 0, 0))
    dg = ImageDraw.Draw(gl)

    for ni, nx in enumerate(NODE_X):
        for li, ly in enumerate(LANE_Y):
            pulse = 0.0
            for i in range(N_P):
                if p_lane[i] == li:
                    px = pkt_x(i, t)
                    if 80 <= px <= 1200:
                        d = abs(px - nx)
                        if d < 70:
                            pulse = max(pulse, 1 - d / 70)
            draw_node(dg, nx, ly, pulse)

    throughput = 0
    for i in range(N_P):
        px = pkt_x(i, t)
        if px > 1200:
            throughput += 1
        if 55 <= px <= 1245:
            ly = LANE_Y[p_lane[i]]
            draw_pkt(dg, int(px), ly, PKT_C[p_ci[i]])

    im.alpha_composite(gl)
    df = ImageDraw.Draw(im)

    # Node labels
    for ni, nx in enumerate(NODE_X):
        df.text((nx, 188), f'N{ni+1}', font=fnt(17), fill=(72, 105, 155), anchor='mt')

    # Throughput counter (top-right of viewport)
    df.text((1192, 188), f'{throughput}', font=fnt(44), fill=(175, 218, 255), anchor='rt')
    df.text((1192, 232), 'PKTS DONE', font=fnt(16), fill=(82, 125, 175), anchor='rt')

    # Status pill [70,500] x [45,125]
    pc = pill_col(t)
    df.rounded_rectangle([70, 45, 500, 125], radius=22, fill=pc)
    label = 'QUEUEING' if t < 4.0 else 'STEADY FLOW'
    df.text((285, 85), label, font=fnt(44), fill=(255, 255, 255), anchor='mm')

    return im.convert('RGB')

for i in range(N_FRAMES):
    sys.stdout.buffer.write(frame(i / FPS).tobytes())
    if (i + 1) % 180 == 0:
        print(f'frame {i+1}/{N_FRAMES}', file=sys.stderr)
