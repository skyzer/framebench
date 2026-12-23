#!/usr/bin/env python3
"""Synthesize stereo 48kHz audio for the orbital telemetry video."""
import numpy as np
import struct
import wave
import os

SAMPLE_RATE = 48000
DURATION = 8.0
N_SAMPLES = int(SAMPLE_RATE * DURATION)
CHANNELS = 2


def db_to_amp(db):
    return 10 ** (db / 20.0)


def write_wav(path, left, right):
    combined = np.column_stack([left, right])
    combined_int = (np.clip(combined, -1.0, 1.0) * 32767).astype(np.int16)
    with wave.open(path, 'w') as wf:
        wf.setnchannels(CHANNELS)
        wf.setsampwidth(2)
        wf.setframerate(SAMPLE_RATE)
        wf.writeframes(combined_int.tobytes())


def make_tone(freq, amp, t, phase=0.0):
    return amp * np.sin(2 * np.pi * freq * t + phase)


def envelope(t, attack=0.01, release=0.05, total=DURATION):
    env = np.ones_like(t)
    n = len(t)
    att_samp = int(attack * SAMPLE_RATE)
    rel_samp = int(release * SAMPLE_RATE)
    env[:att_samp] *= np.linspace(0, 1, att_samp)
    env[n - rel_samp:] *= np.linspace(1, 0, rel_samp)
    return env


def accent_pulse(t_arr, center_t, freq=880.0, dur=0.18, amp=0.35):
    """Short sinusoidal burst for accent pulse."""
    sig = np.zeros(N_SAMPLES)
    start = int((center_t - dur / 2) * SAMPLE_RATE)
    end = int((center_t + dur / 2) * SAMPLE_RATE)
    start = max(0, start)
    end = min(N_SAMPLES, end)
    local_t = t_arr[start:end] - center_t
    pulse_env = np.exp(-((local_t / (dur * 0.3)) ** 2))
    sig[start:end] = amp * pulse_env * np.sin(2 * np.pi * freq * t_arr[start:end])
    return sig


def main():
    os.makedirs("out", exist_ok=True)
    t = np.linspace(0, DURATION, N_SAMPLES, endpoint=False)

    # --- harmonic telemetry tones (continuous background layer) ---
    # fundamental telemetry carrier
    base = make_tone(220.0, db_to_amp(-18), t)
    # harmonics
    h2 = make_tone(440.0, db_to_amp(-22), t, phase=0.3)
    h3 = make_tone(660.0, db_to_amp(-26), t, phase=0.7)
    h4 = make_tone(880.0, db_to_amp(-30), t, phase=1.1)

    # slow LFO modulation on carrier amplitude (telemetry "breathing")
    lfo = 0.4 * np.sin(2 * np.pi * 0.25 * t) + 0.6
    carrier = (base + h2 + h3 + h4) * lfo

    # beacon ping: short repeated tone every ~1.5s
    beacon = np.zeros(N_SAMPLES)
    for ping_t in np.arange(0.5, DURATION, 1.5):
        idx = int(ping_t * SAMPLE_RATE)
        dur_s = int(0.07 * SAMPLE_RATE)
        if idx + dur_s < N_SAMPLES:
            lt = t[idx:idx + dur_s] - ping_t
            env_b = np.exp(-lt / 0.04)
            beacon[idx:idx + dur_s] += db_to_amp(-20) * env_b * np.sin(
                2 * np.pi * 1760.0 * t[idx:idx + dur_s])

    # sub-bass rumble (spacecraft vibration feel)
    rumble = make_tone(55.0, db_to_amp(-24), t) + make_tone(82.5, db_to_amp(-28), t)

    # burn ignition sound: noise burst fading in around t=4.2s
    burn_start = 4.2
    rng = np.random.default_rng(42)
    burn_noise = rng.standard_normal(N_SAMPLES) * db_to_amp(-22)
    burn_env = np.zeros(N_SAMPLES)
    bs = int(burn_start * SAMPLE_RATE)
    ramp = int(0.4 * SAMPLE_RATE)
    if bs < N_SAMPLES:
        ramp_end = min(N_SAMPLES, bs + ramp)
        burn_env[bs:ramp_end] = np.linspace(0, 1, ramp_end - bs)
        if ramp_end < N_SAMPLES:
            burn_env[ramp_end:] = 1.0
    # filter-like effect: multiply burn noise by ascending harmonic series
    burn_tone = make_tone(110.0, 0.5, t) + make_tone(165.0, 0.3, t)
    burn = (burn_noise * 0.4 + burn_tone * 0.6) * burn_env * db_to_amp(-10)

    # --- accent pulses at t=2.0s and t=5.5s ---
    pulse1 = accent_pulse(t, 2.0, freq=1320.0, dur=0.20, amp=0.45)
    pulse2 = accent_pulse(t, 5.5, freq=990.0, dur=0.25, amp=0.50)

    # --- mix ---
    mix = carrier * 0.35 + beacon * 0.8 + rumble * 0.3 + burn * 0.5 + pulse1 + pulse2

    # apply overall envelope (fade in/out)
    env = envelope(t, attack=0.05, release=0.08)
    mix *= env

    # normalize to peak <= -0.5 dBFS
    peak_target = db_to_amp(-0.5)
    current_peak = np.max(np.abs(mix))
    if current_peak > 0:
        mix = mix * (peak_target / current_peak)

    # check RMS
    rms_db = 20 * np.log10(np.sqrt(np.mean(mix ** 2)) + 1e-12)
    print(f"  Audio peak: {20*np.log10(np.max(np.abs(mix))+1e-12):.1f} dBFS")
    print(f"  Audio RMS:  {rms_db:.1f} dBFS")

    # slight stereo spread: delay right channel by ~0.3ms
    delay_samp = int(0.0003 * SAMPLE_RATE)
    left = mix.copy()
    right = np.zeros_like(mix)
    right[delay_samp:] = mix[:-delay_samp]

    write_wav("out/audio.wav", left, right)
    print("Audio written to out/audio.wav")


if __name__ == "__main__":
    main()
