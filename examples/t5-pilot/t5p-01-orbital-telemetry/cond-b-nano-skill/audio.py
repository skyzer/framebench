import numpy as np
from scipy.io import wavfile
from scipy.signal import butter, lfilter

DUR = 8.0; SR = 48000; TAU = 2 * np.pi
N_SAMPLES = int(round(DUR * SR))
span = lambda d: np.arange(int(round(d * SR))) / SR
def filt(x, fc, btype='low'): return lfilter(*butter(2, fc / (0.5 * SR), btype=btype), x)

mix = np.zeros((2, N_SAMPLES), dtype=np.float64)

def put(x, t0, g=1, pan=0.5):
    i = max(0, int(round(t0 * SR))); n = max(0, min(len(x), N_SAMPLES - i))
    if n: mix[0,i:i+n] += x[:n]*g*(1-pan); mix[1,i:i+n] += x[:n]*g*pan

def pulse(freq, dur, decay=5.0):
    t = span(dur); return np.sin(TAU * freq * t) * np.exp(-decay * t)

# Harmonic telemetry drone across full duration
t_all = np.arange(N_SAMPLES) / SR
lfo = 0.6 + 0.4 * np.sin(TAU * 0.25 * t_all)
drone = (np.sin(TAU * 220 * t_all) * 0.5
       + np.sin(TAU * 440 * t_all) * 0.3
       + np.sin(TAU * 660 * t_all) * 0.15
       + np.sin(TAU * 880 * t_all) * 0.07)
drone = filt(drone * lfo, 1800)
put(drone, 0, g=0.28, pan=0.5)

# Rising telemetry sweep 0→8s
sweep_f = 180 + 140 * t_all / DUR
sweep = np.sin(TAU * np.cumsum(sweep_f) / SR) * 0.4
sweep = filt(sweep, 900)
put(sweep, 0, g=0.18, pan=0.45)

# Accent pulse at t=2.0s (cyan ping)
put(pulse(1046, 0.6, 7), 2.0, g=0.65, pan=0.38)
put(pulse(1318, 0.4, 9), 2.0, g=0.45, pan=0.62)
put(pulse(880, 0.5, 6), 2.05, g=0.35, pan=0.5)

# Accent pulse at t=5.5s (burn ignition thud)
put(pulse(220, 0.9, 4), 5.5, g=0.72, pan=0.5)
put(pulse(330, 0.6, 5), 5.5, g=0.55, pan=0.35)
put(pulse(440, 0.5, 6), 5.52, g=0.45, pan=0.65)
put(pulse(660, 0.4, 8), 5.55, g=0.35, pan=0.5)

# Post-burn low rumble 4.2→8s
rng42 = np.random.default_rng(42)
burn_len = N_SAMPLES - int(4.2 * SR)
t_burn = np.arange(burn_len) / SR
rumble = np.sin(TAU * 90 * t_burn) * 0.4 + rng42.standard_normal(burn_len) * 0.08
rumble = filt(filt(rumble, 350), 60, 'high')
put(rumble, 4.2, g=0.22, pan=0.5)

peak = float(np.max(np.abs(mix)))
assert np.isfinite(peak) and peak > 1e-3 and mix.shape == (2, N_SAMPLES), f"audio check failed peak={peak}"
wavfile.write('build/audio.wav', SR, (mix.T / max(peak, 1.0) * 0.88 * 32767).astype(np.int16))
print('audio ok', flush=True)
