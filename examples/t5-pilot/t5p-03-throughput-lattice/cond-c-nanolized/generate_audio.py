import numpy as np
from scipy.io import wavfile
from scipy.signal import lfilter

SAMPLE_RATE = 48000
N = int(SAMPLE_RATE * 8.0)
t = np.linspace(0, 8.0, N, endpoint=False)

rng = np.random.default_rng(42)

hum = (0.040 * np.sin(2*np.pi* 60*t) + 0.020 * np.sin(2*np.pi*120*t)
     + 0.010 * np.sin(2*np.pi*180*t) + 0.005 * np.sin(2*np.pi*240*t))

white = rng.standard_normal(N).astype(np.float32)
pink = lfilter([0.049922035, -0.095993537, 0.050612699, -0.004408786],
               [1.0, -2.494956002, 2.017265875, -0.522189400], white)
pink *= 0.012 / (np.std(pink) + 1e-9)

beat_times = list(np.arange(0.0, 3.76, 0.5)) + [4.0] + list(np.arange(4.2, 7.96, 0.25))
print(f"  Beats: {len(beat_times)}")

click_n = int(0.018 * SAMPLE_RATE)
click_t = np.linspace(0, 0.018, click_n, endpoint=False)
click_wave = (np.exp(-click_t/0.004) * np.sin(2*np.pi*1100*click_t)
            + np.exp(-click_t/0.008) * np.sin(2*np.pi*550*click_t) * 0.35)

clicks = np.zeros(N, dtype=np.float32)
for bt in beat_times:
    s = int(bt * SAMPLE_RATE)
    e = min(s + click_n, N)
    clicks[s:e] += click_wave[:e-s]

audio = (hum + pink) * 0.28 + clicks * 0.72
audio = audio * (0.891 / np.max(np.abs(audio)))

peak = np.max(np.abs(audio))
rms  = np.sqrt(np.mean(audio**2))
print(f"  Peak: {20*np.log10(peak):.2f} dBFS  (limit: -0.5 dBFS)")
print(f"  RMS : {20*np.log10(rms):.2f} dBFS  (range: -32 .. -8 dBFS)")
assert peak <= 0.944
assert 0.025 <= rms <= 0.398

left  = np.clip(audio * 1.05, -0.944, 0.944)
right = np.clip(audio * 0.95, -0.944, 0.944)
wavfile.write("audio.wav", SAMPLE_RATE, (np.stack([left, right], axis=-1) * 32767).astype(np.int16))
print("  Saved audio.wav")
