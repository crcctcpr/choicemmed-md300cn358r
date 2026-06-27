#!/usr/bin/env python3
"""
make_sample_capture.py — synthesize a SAMPLE Choicemmed MD300CN358R notify log.

This generates *synthetic* PPG + vitals frames in the exact wire format the
device emits on characteristic FFF1, so you can exercise the parser, the HRV
pipeline and the dashboard WITHOUT any hardware (and without anyone's real
biometric data). The numbers are made up.

Frame formats reproduced (see README "BLE protocol"):
  • Status / vitals — 13 bytes: 3e SS 00 HH 00 BB 20 00 00 00 00 PP f0
  • PPG waveform    — 16 bytes: 01 [LO HI 01]x5  (uint16-LE samples, ~120 Hz)

Usage:
  python3 scripts/make_sample_capture.py [seconds] [out.log]
  # default: 30 s -> captures/sample_notify.log
"""
import math
import struct
import sys
from pathlib import Path

SECONDS = int(sys.argv[1]) if len(sys.argv) > 1 else 30
OUT = Path(sys.argv[2]) if len(sys.argv) > 2 else (
    Path(__file__).resolve().parent.parent / "captures" / "sample_notify.log")

PPG_HZ = 120.0          # waveform sample rate
SAMPLES_PER_FRAME = 5   # 16-byte frame carries 5 samples
HR_BPM = 72.0           # nominal heart rate
HRV_MS = 35.0           # sinus-arrhythmia style beat-to-beat wobble
SPO2 = 97
PI = 8.4                # perfusion index (%)


def ppg_value(phase: float) -> int:
    """A crude but PPG-looking pulse: systolic upstroke + dicrotic notch."""
    p = phase % 1.0
    systolic = math.exp(-((p - 0.18) ** 2) / 0.006)
    dicrotic = 0.35 * math.exp(-((p - 0.45) ** 2) / 0.010)
    baseline = 0.15 * math.sin(2 * math.pi * p)
    a = systolic + dicrotic + baseline           # ~0..1.4
    return max(0, min(65535, int(8000 + 9000 * a)))


def main():
    OUT.parent.mkdir(parents=True, exist_ok=True)
    dt = 1.0 / PPG_HZ
    n_total = int(SECONDS * PPG_HZ)

    # Build a beat phase that advances with per-beat HRV jitter.
    phase = 0.0
    beat_period = 60.0 / HR_BPM
    # deterministic pseudo-jitter (no RNG dependency)
    jitter = lambda i: (HRV_MS / 1000.0) * math.sin(i * 0.7) * 0.5

    samples = []
    beat_idx = 0
    last_beat_phase = 0.0
    for i in range(n_total):
        cur_period = beat_period + jitter(beat_idx)
        phase += dt / cur_period
        if phase - last_beat_phase >= 1.0:
            last_beat_phase += 1.0
            beat_idx += 1
        samples.append(ppg_value(phase))

    lines = []
    next_status = 0.0
    for fi in range(0, len(samples) - SAMPLES_PER_FRAME, SAMPLES_PER_FRAME):
        t = fi / PPG_HZ
        # ~1 Hz status frame interleaved
        if t >= next_status:
            next_status += 1.0
            st = bytes([0x3E, SPO2, 0x00, int(round(HR_BPM)), 0x00, 3, 0x20,
                        0, 0, 0, 0, int(round(PI * 10)), 0xF0])
            lines.append(f"{t:8.3f}  FFF1  len=13  {st.hex()}")
        frame = bytearray([0x01])
        for k in range(SAMPLES_PER_FRAME):
            frame += struct.pack("<H", samples[fi + k]) + b"\x01"
        lines.append(f"{t:8.3f}  FFF1  len=16  {frame.hex()}")

    OUT.write_text("\n".join(lines) + "\n")
    print(f"wrote {len(lines)} frames ({SECONDS}s synthetic) -> {OUT}")


if __name__ == "__main__":
    main()
