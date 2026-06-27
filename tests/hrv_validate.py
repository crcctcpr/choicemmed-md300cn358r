#!/usr/bin/env python3
"""
Validate the MD300CN358R HRV pipeline against synthetic ground truth.

Method: build a PPG signal from a KNOWN injected IBI sequence, run it through
the real pipeline (app/analysis.py), compare recovered metrics to the true
metrics computed directly from the injected IBIs.
"""
import sys
from pathlib import Path
import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import app.analysis as A

rng = np.random.default_rng(42)

# ---- ground-truth metric formulas (canonical Task Force 1996 defs) ----
def true_rmssd(ibi): d=np.diff(ibi); return float(np.sqrt(np.mean(d*d)))
def true_sdnn(ibi):  return float(np.std(ibi, ddof=1))
def true_pnn50(ibi): return float(100.0*np.mean(np.abs(np.diff(ibi))>50.0))
def true_hr(ibi):    return 60000.0/float(np.mean(ibi))

# ---- PPG synthesis from a known IBI sequence ----
def synth_ppg(ibi_ms, fs=128, sys_off=0.15, jitter_ms=2.0, noise=0.02, resp_hz=0.25):
    onsets = np.cumsum(np.concatenate([[0.0], ibi_ms/1000.0]))   # beat onset times (s)
    T = onsets[-1] + 1.0
    # device-uniform 128 Hz grid with small transport jitter on timestamps
    n = int(T*fs)
    t = np.arange(n)/fs + rng.normal(0, jitter_ms/1000.0, n)
    t = np.sort(t)
    y = np.full_like(t, 2.0)                                     # DC offset
    y += 0.30*np.sin(2*np.pi*resp_hz*t)                          # respiration (sub-0.7Hz, must be filtered out)
    for on in onsets[:-1]:
        tau = t - on
        sysw = np.exp(-((tau-sys_off)/0.045)**2)                 # systolic peak @ on+0.15s (constant offset)
        dic  = 0.45*np.exp(-((tau-0.42)/0.090)**2)              # dicrotic notch/bump
        y += sysw + dic
    y += rng.normal(0, noise, len(t))                           # sensor noise
    return t, y

# ---- run the real pipeline on (t,y), mirroring compute_hrv() exactly ----
def run_pipeline(t, y, fs=A.RESAMPLE_HZ):
    t_u, y_u = A.resample_uniform(t, y, fs)
    y_bp = A.bandpass(y_u, fs)
    pk = A.detect_peaks(y_bp, fs)
    peak_t = t_u[pk]
    raw = A.ibis_from_peaks(peak_t.tolist())
    clean = A.clean_ibis(raw)
    return clean, len(pk)

def report(name, true_ibi, clean):
    print(f"\n=== {name} ===")
    print(f"  beats:   true {len(true_ibi)+1:3d}  recovered {len(clean)+1 if len(clean) else 0:3d}")
    rows = [
        ("mean HR (bpm)", true_hr(true_ibi),   60000.0/np.mean(clean)),
        ("mean IBI (ms)", float(np.mean(true_ibi)), float(np.mean(clean))),
        ("RMSSD   (ms)",  true_rmssd(true_ibi), A.rmssd(clean)),
        ("SDNN    (ms)",  true_sdnn(true_ibi),  A.sdnn(clean)),
        ("pNN50   (%)",   true_pnn50(true_ibi), A.pnn50(clean)),
    ]
    print(f"  {'metric':14s} {'true':>9s} {'recovered':>10s} {'abs err':>9s} {'% err':>7s}")
    out = {}
    for label, tv, rv in rows:
        ae = rv - tv
        pe = (ae/tv*100) if tv else float('nan')
        print(f"  {label:14s} {tv:9.2f} {rv:10.2f} {ae:+9.2f} {pe:+6.1f}%")
        out[label.split()[0]] = (tv, rv, ae)
    return out

# ============ scenarios ============
# A. low HRV, steady ~60 bpm
ibiA = 1000 + rng.normal(0, 8, 180); 
# B. moderate HRV with RSA (respiratory sinus arrhythmia), ~68 bpm
k = np.arange(180); ibiB = 882 + 45*np.sin(2*np.pi*0.25*np.cumsum(np.full(180,0.882))) + rng.normal(0,10,180)
# C. high HRV ~63 bpm
ibiC = 950 + rng.normal(0, 55, 180)
# D. moderate + 2 injected ectopics (should be rejected by clean_ibis)
ibiD = (882 + rng.normal(0,12,180)).copy(); ibiD[60]=430; ibiD[120]=1650

R = {}
for name, ibi in [("A  low-HRV steady 60bpm", ibiA),
                  ("B  moderate RSA 68bpm", ibiB),
                  ("C  high-HRV 63bpm", ibiC)]:
    t,y = synth_ppg(ibi); clean,npk = run_pipeline(t,y); R[name[0]] = report(name, ibi, clean)

# scenario D: compare recovered against the cleaned TRUE series (ectopics removed)
t,y = synth_ppg(ibiD); clean,npk = run_pipeline(t,y)
true_clean_D = A.clean_ibis(ibiD)   # what an ideal cleaner keeps
report("D  ectopic-rejection (vs ideally-cleaned truth)", true_clean_D, clean)
print(f"   [ectopic check] injected 2 ectopics (430ms,1650ms); "
      f"true kept {len(true_clean_D)}/{len(ibiD)}, pipeline kept {len(clean)}")

# ============ quantization-floor diagnostic ============
print("\n=== RMSSD noise-floor vs resample rate (scenario A, true RMSSD=%.2f ms) ===" % true_rmssd(ibiA))
for fs in (100, 200, 500, 1000):
    t,y = synth_ppg(ibiA)
    clean,_ = run_pipeline(t,y,fs=fs)
    print(f"  resample {fs:4d} Hz -> recovered RMSSD {A.rmssd(clean):6.2f} ms")

# ============ metric-formula hand-check ============
print("\n=== metric formula hand-check (fixed vector) ===")
v = np.array([800.,820.,790.,860.,810.])
# successive diffs: 20,-30,70,-50 -> sq:400,900,4900,2500 mean=2175 sqrt=46.6369
# |diff| = 20,30,70,50 ; strictly >50 -> only 70 -> 1 of 4 = 25%
print(f"  RMSSD : pipeline {A.rmssd(v):.4f}  expected 46.6369")
print(f"  SDNN  : pipeline {A.sdnn(v):.4f}  expected {np.std(v,ddof=1):.4f}")
print(f"  pNN50 : pipeline {A.pnn50(v):.4f}  expected 25.0000")

# ============ PASS/FAIL regression gate ============
# Tolerances reflect validated behaviour at RESAMPLE_HZ=250 with interpolation.
fails = []
def check(cond, msg):
    print(f"  [{'PASS' if cond else 'FAIL'}] {msg}")
    if not cond: fails.append(msg)

print("\n=== regression gate ===")
check(abs(A.rmssd(v) - 46.6369) < 1e-3, "RMSSD formula exact on fixed vector")
check(abs(A.sdnn(v)  - float(np.std(v, ddof=1))) < 1e-9, "SDNN formula matches np.std(ddof=1)")
check(abs(A.pnn50(v) - 25.0) < 1e-9, "pNN50 formula = 25% on fixed vector")
for s in ("A", "B", "C"):
    hr_tv, hr_rv, _ = R[s]["mean"]
    check(abs(hr_rv - hr_tv) / hr_tv < 0.01, f"scenario {s}: mean-HR within 1%")
# low-HRV RMSSD bias must stay controlled (was +24% at 100Hz; <10% after fix)
a_tv, a_rv, _ = R["A"]["RMSSD"]
check((a_rv - a_tv) / a_tv < 0.12, "scenario A: low-HRV RMSSD bias < 12% (resample-fix guard)")
# moderate/high HRV must stay tight
for s in ("B", "C"):
    tv, rv, _ = R[s]["RMSSD"]
    check(abs(rv - tv) / tv < 0.05, f"scenario {s}: RMSSD within 5%")

print(f"\n{'ALL PASS' if not fails else f'{len(fails)} FAILURE(S)'}")
sys.exit(1 if fails else 0)
