#!/usr/bin/env python3
"""plot_session.py — render SpO2/HR/PI from an oxi.py CSV log.

usage: plot_session.py <csv> [out.png]
"""
import csv
import datetime as dt
import sys
from pathlib import Path

import matplotlib.pyplot as plt
import matplotlib.dates as mdates

if len(sys.argv) < 2:
    sys.exit("usage: plot_session.py <csv> [out.png]")

csv_path = Path(sys.argv[1])
out_path = Path(sys.argv[2]) if len(sys.argv) > 2 else csv_path.with_suffix(".png")

ts, spo2, hr, pi = [], [], [], []
with open(csv_path) as fh:
    for r in csv.DictReader(fh):
        ts.append(dt.datetime.fromisoformat(r["ts_iso"]))
        spo2.append(int(r["spo2"]))
        hr.append(int(r["hr"]))
        pi.append(float(r["pi"]))

fig, axes = plt.subplots(3, 1, figsize=(11, 7), sharex=True,
                         gridspec_kw={"height_ratios": [1, 1, 1], "hspace": 0.08})

# SpO2
axes[0].plot(ts, spo2, color="#c0392b", lw=1.4)
axes[0].axhspan(95, 100, color="#2ecc71", alpha=0.08)
axes[0].set_ylabel("SpO₂  (%)")
axes[0].set_ylim(min(90, min(spo2) - 2), 100)
axes[0].grid(alpha=0.25)
axes[0].set_title(f"Choicemmed MD300CN358R — {ts[0]:%Y-%m-%d %H:%M:%S}  "
                  f"({(ts[-1]-ts[0]).total_seconds():.0f}s, {len(ts)} samples)",
                  fontsize=11)

# HR
axes[1].plot(ts, hr, color="#2980b9", lw=1.4)
axes[1].set_ylabel("HR  (bpm)")
axes[1].grid(alpha=0.25)

# PI
axes[2].plot(ts, pi, color="#8e44ad", lw=1.2)
axes[2].set_ylabel("PI  (%)")
axes[2].set_xlabel("time")
axes[2].grid(alpha=0.25)
axes[2].xaxis.set_major_formatter(mdates.DateFormatter("%H:%M:%S"))

# stats footer
import statistics as s
foot = (f"SpO₂ med {s.median(spo2):.0f}%  ({min(spo2)}–{max(spo2)})    "
        f"HR mean {s.mean(hr):.1f} bpm  σ={s.stdev(hr):.1f}  ({min(hr)}–{max(hr)})    "
        f"PI mean {s.mean(pi):.2f}%  ({min(pi):.1f}–{max(pi):.1f})")
fig.text(0.5, 0.005, foot, ha="center", fontsize=9, color="#555")

fig.tight_layout(rect=[0, 0.02, 1, 1])
fig.savefig(out_path, dpi=140)
print(f"saved {out_path}")
