import numpy as np
from scipy.io import wavfile
from scipy.signal import butter, lfilter

DUR, SR = 8.0, 48000
N_SAMPLES = int(round(DUR * SR))
TAU = 2 * np.pi
VX = 200.0
NODE_X = [304, 528, 752, 976]

rng = np.random.default_rng(7)
N_P = 24
rng.integers(0, 3, N_P)           # advance past p_lane (match render.py)
p_t0 = rng.uniform(-3.0, 5.5, N_P)

mix = np.zeros((2, N_SAMPLES))

def filt(x, fc, btype='low'):
    b, a = butter(2, np.array(fc, float) / (0.5 * SR), btype=btype)
    return lfilter(b, a, x)

def click():
    t = np.arange(int(0.04 * SR)) / SR
    s = (np.sin(TAU * 1800 * t) * 0.6 + np.sin(TAU * 600 * t) * 0.4) * np.exp(-100 * t)
    return filt(s, [200, 6000], 'bandpass')

ck = click()

def put(x, t0, g=1.0, pan=0.5):
    i = max(0, int(round(t0 * SR)))
    n = max(0, min(len(x), N_SAMPLES - i))
    if n:
        mix[0, i:i+n] += x[:n] * g * (1 - pan)
        mix[1, i:i+n] += x[:n] * g * pan

# Queueing phase: slow rhythm
for t0 in np.arange(0.3, 3.8, 0.5):
    put(ck, float(t0), g=0.5)

# Steady flow: 4 Hz rhythm
for t0 in np.arange(4.2, 8.0, 0.25):
    put(ck, float(t0), g=0.9)

# Packet-at-node processing clicks
for i in range(N_P):
    for nx in NODE_X:
        t_hit = p_t0[i] + (nx - 80) / VX
        if 0.0 <= t_hit < DUR:
            put(ck, t_hit, g=0.25)

peak = float(np.max(np.abs(mix)))
assert np.isfinite(peak) and peak > 1e-3 and mix.shape == (2, N_SAMPLES)
wavfile.write('build/audio.wav', SR, (mix.T / max(peak, 1.0) * 0.88 * 32767).astype(np.int16))
print('audio ok', file=__import__('sys').stderr)
