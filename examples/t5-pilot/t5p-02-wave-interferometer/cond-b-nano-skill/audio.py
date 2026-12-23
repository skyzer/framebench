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
    if n: mix[0, i:i+n] += x[:n] * g * (1 - pan); mix[1, i:i+n] += x[:n] * g * pan

# Sustained interference chord: beating pairs near 220 Hz
t_all = span(DUR)
env_base = np.exp(-0.15 * t_all / DUR * DUR)
for freq, pan, g in [(219, .2, .4), (221, .8, .4), (329, .3, .25), (331, .7, .25),
                      (440, .5, .2), (110, .5, .15)]:
    put(np.sin(TAU * freq * t_all) * env_base, 0, g, pan)

# Harmonic swell centered at t=4.0s, duration 3.0s
sw_dur = 3.0; t_sw = span(sw_dur)
sw_env = np.sin(np.pi * np.arange(len(t_sw)) / len(t_sw))
swell_tones = [(110,.5,.7), (220,.4,.7), (330,.3,.7), (440,.35,.7),
               (550,.25,.7), (660,.2,.7), (880,.15,.7)]
for i, (freq, g, _) in enumerate(swell_tones):
    pan = i / (len(swell_tones) - 1)
    put(np.sin(TAU * freq * t_sw) * sw_env, 2.5, g, pan)

# Low rumble swell
t_rumble = span(2.0)
rumble = filt(np.random.default_rng(42).standard_normal(len(t_rumble)), 80) * np.sin(np.pi * np.arange(len(t_rumble)) / len(t_rumble))
put(rumble, 3.0, 0.4, 0.5)

peak = float(np.max(np.abs(mix)))
assert np.isfinite(peak) and peak > 1e-3 and mix.shape == (2, N_SAMPLES)
wavfile.write('build/audio.wav', SR, (mix.T / max(peak, 1.0) * 0.88 * 32767).astype(np.int16))
print('audio ok', flush=True)
