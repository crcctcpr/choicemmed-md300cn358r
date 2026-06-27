"""PPG → IBI → HRV analysis.

Pipeline:
  raw PPG (~120 Hz: 24 packets/s × 5 samples, mildly irregular transport)
    → resample onto uniform 250 Hz grid
    → 0.7–5 Hz Butterworth bandpass (cardiac band, removes resp + DC + HF noise)
    → scipy.signal.find_peaks (min 0.40 s gap = max 150 bpm, prominence-gated)
    → IBI sequence (ms)
    → reject physiologically impossible IBIs (< 300 ms or > 2000 ms)
    → reject ectopic-like beats (|Δ| > 25% of local 5-beat median)
    → interpolate rejected beats (local median) rather than delete
    → HRV metrics:
        RMSSD  = sqrt(mean((Δ-IBI)²))         (vagal/parasympathetic, short-record gold std)
        SDNN   = std(IBI)                     (overall variability)
        pNN50  = % of |Δ-IBI| > 50 ms         (parasympathetic activity)
        mean_HR = 60000 / mean(IBI)

Respiratory rate:
  PI series (1 Hz) → detrend → find peaks with ≥ 2 s spacing → rate in breaths/min.
  Falls back to PPG-amplitude envelope if PI is too flat.

Interpretation notes (general HRV background — not medical advice):
- Short-term resting RMSSD is the most defensible single metric; a 5-minute
  minimum recording is ideal, though shorter windows are still directionally
  indicative.
- A *trend* across many sessions is more meaningful than any single number.
"""
from __future__ import annotations

import logging
import statistics
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Sequence

import numpy as np
from scipy.signal import butter, filtfilt, find_peaks

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from app import db  # noqa: E402

log = logging.getLogger("analysis")

ANALYSIS_VERSION = 1
RESAMPLE_HZ = 250  # uniform grid for filtering; ≥250 keeps the peak-time
# quantization floor off RMSSD (±5 ms at 100 Hz inflated low-HRV records ~+20%).


@dataclass
class HRVResult:
    n_beats: int
    mean_ibi_ms: float
    mean_hr_bpm: float
    rmssd_ms: float
    sdnn_ms: float
    pnn50_pct: float
    peak_t_s: list[float]      # peak times in seconds from session start
    ibi_t_s: list[float]       # midpoint time of each IBI (for plotting)
    ibi_ms: list[float]        # cleaned IBI sequence

    def as_db_dict(self) -> dict:
        return {
            "n_beats":  self.n_beats,
            "mean_ibi_ms": self.mean_ibi_ms,
            "rmssd_ms": self.rmssd_ms,
            "sdnn_ms":  self.sdnn_ms,
            "pnn50_pct": self.pnn50_pct,
        }


# ---------- PPG → peaks → IBIs ----------

def resample_uniform(t_s: np.ndarray, y: np.ndarray, fs: int) -> tuple[np.ndarray, np.ndarray]:
    """Linear-interp PPG onto a uniform fs-Hz grid."""
    if len(t_s) < 2:
        return np.array([]), np.array([])
    t_uniform = np.arange(t_s[0], t_s[-1], 1.0 / fs)
    y_uniform = np.interp(t_uniform, t_s, y)
    return t_uniform, y_uniform


def bandpass(y: np.ndarray, fs: int, lo: float = 0.7, hi: float = 5.0, order: int = 3) -> np.ndarray:
    nyq = fs / 2
    b, a = butter(order, [lo / nyq, hi / nyq], btype="band")
    return filtfilt(b, a, y)


def detect_peaks(y_filtered: np.ndarray, fs: int) -> np.ndarray:
    """Find systolic peaks in band-passed PPG. Returns sample indices."""
    min_distance = int(fs * 0.40)               # 150 bpm cap
    prominence = max(float(np.std(y_filtered)) * 0.5, 1e-6)
    peaks, _ = find_peaks(y_filtered, distance=min_distance, prominence=prominence)
    return peaks


def ibis_from_peaks(peak_t_s: Sequence[float]) -> np.ndarray:
    """Inter-beat intervals in milliseconds."""
    if len(peak_t_s) < 2:
        return np.array([])
    return np.diff(np.asarray(peak_t_s)) * 1000.0


def clean_ibis(ibi_ms: np.ndarray, window: int = 5, dev_frac: float = 0.25) -> np.ndarray:
    """Reject physiologically impossible / ectopic-like IBIs and INTERPOLATE them.

    1. Hard range: 300..2000 ms (30..200 bpm).
    2. Each IBI must lie within ±dev_frac of the rolling median of `window` neighbours.

    Rejected beats are replaced by the local median rather than deleted, so the
    successive-difference series is never spliced across a gap (a deletion makes
    diff() bridge two non-adjacent beats, inflating RMSSD/SDNN around every
    correction). Length is preserved.
    """
    if len(ibi_ms) == 0:
        return ibi_ms
    ibi = np.asarray(ibi_ms, dtype=float).copy()
    if len(ibi) < window:
        # too short to median-filter; fall back to hard-range deletion
        return ibi[(ibi >= 300) & (ibi <= 2000)]
    out = ibi.copy()
    half = window // 2
    for i, v in enumerate(ibi):
        lo = max(0, i - half)
        hi = min(len(ibi), i + half + 1)
        local = np.delete(ibi[lo:hi], min(i - lo, hi - lo - 1))  # neighbours, self excluded
        if len(local) == 0:
            continue
        med = float(np.median(local))
        in_range = 300.0 <= v <= 2000.0
        near_med = med > 0 and abs(v - med) / med <= dev_frac
        if not (in_range and near_med):
            out[i] = med   # interpolate rather than drop
    return out


# ---------- HRV metrics ----------

def rmssd(ibi_ms: np.ndarray) -> float:
    if len(ibi_ms) < 2:
        return float("nan")
    d = np.diff(ibi_ms)
    return float(np.sqrt(np.mean(d * d)))


def sdnn(ibi_ms: np.ndarray) -> float:
    if len(ibi_ms) < 2:
        return float("nan")
    return float(np.std(ibi_ms, ddof=1))


def pnn50(ibi_ms: np.ndarray) -> float:
    if len(ibi_ms) < 2:
        return float("nan")
    d = np.abs(np.diff(ibi_ms))
    return float(100.0 * np.mean(d > 50.0))


# ---------- session orchestration ----------

def compute_hrv(sid: int) -> HRVResult | None:
    """Pure analysis pass — read samples, return HRVResult, do NOT persist.

    Used by the server to render peaks/IBIs in the UI without touching the DB.
    """
    ppg = db.get_ppg_samples(sid)
    if len(ppg) < 200:
        return None
    t = np.array([r["t_ms"] / 1000.0 for r in ppg], dtype=float)
    y = np.array([r["value"]         for r in ppg], dtype=float)
    t_u, y_u = resample_uniform(t, y, RESAMPLE_HZ)
    if len(y_u) < 200:
        return None
    y_bp = bandpass(y_u, RESAMPLE_HZ)
    peak_idx = detect_peaks(y_bp, RESAMPLE_HZ)
    peak_t = t_u[peak_idx].tolist()
    raw_ibi = ibis_from_peaks(peak_t)
    clean = clean_ibis(raw_ibi)
    if len(clean) < 2:
        return None
    return HRVResult(
        n_beats=len(clean),
        mean_ibi_ms=float(np.mean(clean)),
        mean_hr_bpm=60000.0 / float(np.mean(clean)),
        rmssd_ms=rmssd(clean),
        sdnn_ms=sdnn(clean),
        pnn50_pct=pnn50(clean),
        peak_t_s=peak_t,
        ibi_t_s=[(peak_t[i] + peak_t[i + 1]) / 2 for i in range(len(peak_t) - 1)],
        ibi_ms=clean.tolist(),
    )


def analyze_session(sid: int) -> HRVResult | None:
    """Run the full pipeline and persist HRV + RR metrics to the session row."""
    s = db.get_session(sid)
    if not s:
        return None
    res = compute_hrv(sid)
    if not res:
        log.info("session %d: insufficient data for HRV", sid)
        return None
    status = db.get_status_samples(sid)
    rr = respiratory_rate_from_pi([(r["t_ms"] / 1000.0, r["pi"]) for r in status if r["pi"] is not None])
    db.update_analysis(sid, res, rr_brpm=rr, version=ANALYSIS_VERSION)
    log.info("session %d: HRV  n=%d  RMSSD=%.1f  SDNN=%.1f  pNN50=%.1f%%  HR=%.1f  RR=%s",
             sid, res.n_beats, res.rmssd_ms, res.sdnn_ms, res.pnn50_pct, res.mean_hr_bpm,
             f"{rr:.1f}" if rr else "—")
    return res


def respiratory_rate_from_pi(samples: list[tuple[float, float]]) -> float | None:
    """Estimate breathing rate (brpm) from PI series.

    Needs ≥ 60 s of 1-Hz data so we see enough complete respiratory cycles.
    Returns None outside the plausible 6–40 brpm range — bogus estimates from
    too-short or too-flat signals would be misleading.
    """
    if len(samples) < 60:
        return None
    t = np.array([s[0] for s in samples])
    pi = np.array([s[1] for s in samples])
    span = float(t[-1] - t[0])
    if span < 60:
        return None
    coef = np.polyfit(t, pi, 1)
    pi_dt = pi - np.polyval(coef, t)
    fs = 1.0 / np.median(np.diff(t))
    min_dist = max(int(fs * 1.8), 1)  # ≥ 1.8 s between breaths (≤ ~33 brpm)
    prominence = max(float(np.std(pi_dt)) * 0.3, 1e-4)
    peaks, _ = find_peaks(pi_dt, distance=min_dist, prominence=prominence)
    if len(peaks) < 3:
        return None
    cycle_span_s = float(t[peaks[-1]] - t[peaks[0]])
    if cycle_span_s <= 0:
        return None
    rate = 60.0 * (len(peaks) - 1) / cycle_span_s
    if rate < 6 or rate > 40:
        return None
    return float(rate)


def analyze_all(only_missing: bool = False) -> int:
    n = 0
    with db.connect() as c:
        q = "SELECT id FROM sessions"
        if only_missing:
            q += " WHERE rmssd_ms IS NULL"
        q += " ORDER BY id"
        ids = [r["id"] for r in c.execute(q).fetchall()]
    for sid in ids:
        try:
            if analyze_session(sid):
                n += 1
        except Exception as e:
            log.exception("session %d analysis failed: %s", sid, e)
    return n


def run(argv=None):
    import argparse
    ap = argparse.ArgumentParser(description="HRV/RR analysis")
    ap.add_argument("--session", type=int, help="analyze a specific session id")
    ap.add_argument("--all", action="store_true", help="analyze every session")
    ap.add_argument("--missing", action="store_true", help="analyze only sessions without RMSSD")
    ap.add_argument("--debug", action="store_true")
    args = ap.parse_args(argv)
    logging.basicConfig(
        format="%(asctime)s  %(levelname)-5s  %(message)s",
        datefmt="%H:%M:%S",
        level=logging.DEBUG if args.debug else logging.INFO,
    )
    db.init()
    if args.session:
        analyze_session(args.session)
    elif args.all or args.missing:
        n = analyze_all(only_missing=args.missing)
        log.info("analyzed %d session(s)", n)
    else:
        ap.error("specify --session N, --all, or --missing")


if __name__ == "__main__":
    run()
