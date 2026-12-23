import numpy as np
from scipy.io import wavfile
from scipy.signal import lfilter

SEED        = 42
SAMPLE_RATE = 48000
DURATION    = 8.0
N           = int(SAMPLE_RATE * DURATION)
t_arr       = np.linspace(0, DURATION, N, endpoint=False)

rng = np.random.default_rng(SEED)

# --- Background mechanical hum (60 Hz + harmonics) ---
hum = (  0.040 * np.sin(2 * np.pi *  60 * t_arr)
        + 0.020 * np.sin(2 * np.pi * 120 * t_arr)
        + 0.010 * np.sin(2 * np.pi * 180 * t_arr)
        + 0.005 * np.sin(2 * np.pi * 240 * t_arr))

# Pink-ish noise for mechanical texture (IIR approximation of 1/f)
white  = rng.standard_normal(N).astype(np.float32)
b_pink = np.array([0.049922035, -0.095993537, 0.050612699, -0.004408786])
a_pink = np.array([1.0, -2.494956002, 2.017265875, -0.522189400])
pink   = lfilter(b_pink, a_pink, white)
pink  *= 0.012 / (np.std(pink) + 1e-9)   # normalise texture level

background = hum + pink

# --- Beat click synthesis ---
def speed_factor(tt: float) -> float:
    if tt < 3.8:
        return 0.3
    elif tt < 4.2:
        return 0.3 + (tt - 3.8) / 0.4 * 0.7
    return 1.0

# Queueing phase: beat every 0.5 s
# Steady-flow phase: beat every 0.25 s
beat_times = []
bt = 0.0
while bt <= 3.75:
    beat_times.append(bt)
    bt += 0.5
beat_times.append(4.0)   # transition thump
bt = 4.2
while bt <= 7.95:
    beat_times.append(bt)
    bt += 0.25

print(f"  Beats: {len(beat_times)}")

CLICK_DUR  = 0.018          # seconds
CLICK_FREQ = 1100.0         # Hz
click_n    = int(CLICK_DUR * SAMPLE_RATE)
click_t    = np.linspace(0, CLICK_DUR, click_n, endpoint=False)
click_env  = np.exp(-click_t / 0.004)                            # 4 ms τ
click_wave = click_env * np.sin(2 * np.pi * CLICK_FREQ * click_t)

# Secondary softer click (body resonance) at half frequency
body_env   = np.exp(-click_t / 0.008)
body_wave  = body_env * np.sin(2 * np.pi * (CLICK_FREQ / 2) * click_t) * 0.35
click_wave = click_wave + body_wave

clicks = np.zeros(N, dtype=np.float32)
for bt in beat_times:
    s = int(bt * SAMPLE_RATE)
    e = min(s + click_n, N)
    clicks[s:e] += click_wave[:e - s]

# --- Mix ---
audio = background * 0.28 + clicks * 0.72

# --- Normalise to peak = -1.0 dBFS (0.891) ---
peak = np.max(np.abs(audio))
audio = audio * (0.891 / peak)

peak_final = np.max(np.abs(audio))
rms_final  = np.sqrt(np.mean(audio ** 2))
peak_db    = 20 * np.log10(peak_final)
rms_db     = 20 * np.log10(rms_final)
print(f"  Peak: {peak_db:.2f} dBFS  (limit: -0.5 dBFS)")
print(f"  RMS : {rms_db:.2f} dBFS  (range: -32 .. -8 dBFS)")

assert peak_final <= 0.944,  f"Peak too high: {peak_db:.2f} dBFS"
assert rms_final  >= 0.025,  f"RMS too low : {rms_db:.2f} dBFS"
assert rms_final  <= 0.398,  f"RMS too high: {rms_db:.2f} dBFS"

# Slight stereo spread: left/right channels panned ±5 %
left  = audio * 1.05
right = audio * 0.95
# Clip after spread
left  = np.clip(left,  -0.944, 0.944)
right = np.clip(right, -0.944, 0.944)

stereo = np.stack([left, right], axis=-1)
int16  = (stereo * 32767).astype(np.int16)
wavfile.write("audio.wav", SAMPLE_RATE, int16)
print("  Saved audio.wav")
