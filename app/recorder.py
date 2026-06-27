"""BLE auto-detect recorder daemon.

Scan loop:
  1. BleakScanner.discover(8s)
  2. If a MD300CN* device appears → connect → record session
  3. On disconnect (finger removed → device powers off → BleakClient drops),
     close out the session, then loop back to scanning.

FFF1 notify carries two frame shapes:
  • 13-byte status frames (~1 Hz)  → SpO2/HR/PI
  • 16-byte waveform frames (~24 Hz, 5 samples each) → raw PPG for HRV
"""
from __future__ import annotations

import argparse
import asyncio
import datetime as dt
import logging
import signal
import sys
import time
from pathlib import Path

# allow `python -m app record` or `python recorder.py`
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from app import db  # noqa: E402

from bleak import BleakClient, BleakScanner
from bleak.exc import BleakError

NAME_PREFIX = "MD300CN"
FFF1 = "0000fff1-0000-1000-8000-00805f9b34fb"
SCAN_INTERVAL_S = 6.0
SCAN_DURATION_S = 8.0
FLUSH_INTERVAL_S = 2.0

log = logging.getLogger("recorder")


class SessionRecorder:
    """Per-connection state: buffers samples and flushes periodically."""

    def __init__(self, session_id: int, t0: float):
        self.sid = session_id
        self.t0 = t0
        self._status_buf: list[tuple] = []
        # PPG packet timestamps for later interpolation
        self._ppg_packets: list[tuple[float, list[int]]] = []

    _raw_log_count = 0

    def on_notify(self, _handle, data: bytearray):
        now = time.monotonic() - self.t0
        t_ms = int(now * 1000)
        b = bytes(data)
        if log.isEnabledFor(logging.DEBUG) and self._raw_log_count < 30:
            log.debug("raw  t=%.3f  len=%d  %s", now, len(b), b.hex())
            self._raw_log_count += 1
        if len(b) == 13 and b[0] == 0x3E and b[12] == 0xF0:
            self._status_buf.append((t_ms, b[1], b[3], b[5], b[11] / 10.0))
            return
        if len(b) == 16:
            # PPG frame format: [0x01 start] + 5 × [LO HI FLAG]
            #   1 + 5*3 = 16 bytes exactly, no MTU spanning.
            #   Value is uint16-LE; FLAG byte (offset 3,6,9,12,15) is opaque (00 or 01).
            if b[0] != 0x01:
                log.debug("ppg frame missing start 01: %s", b.hex())
                return
            samples = [b[1 + i * 3] | (b[2 + i * 3] << 8) for i in range(5)]
            self._ppg_packets.append((now, samples))
            return
        # unknown frame shape — log once per kind for visibility
        log.debug("unknown frame len=%d data=%s", len(b), b.hex())

    async def flusher(self, stop: asyncio.Event):
        """Periodically push buffered status rows to SQLite."""
        while not stop.is_set():
            try:
                await asyncio.wait_for(stop.wait(), timeout=FLUSH_INTERVAL_S)
            except asyncio.TimeoutError:
                pass
            self.flush_status()

    def flush_status(self):
        if not self._status_buf:
            return
        rows, self._status_buf = self._status_buf, []
        try:
            db.insert_status(self.sid, rows)
        except Exception as e:
            log.exception("status flush failed: %s", e)

    def finalize(self):
        """Flush remaining status rows and explode PPG packets into per-sample rows.

        We don't know the inter-sample period precisely (~8 ms @ 120 Hz nominal),
        but we know each packet's arrival time. Interpolate uniformly between
        consecutive packet arrivals — the resulting per-sample t_ms is accurate
        enough for IBI/HRV (which only cares about peak-to-peak spacing).
        """
        self.flush_status()
        rows: list[tuple[int, int]] = []
        prev_arrival = 0.0
        for i, (arrival, samples) in enumerate(self._ppg_packets):
            if i == 0:
                # estimate the packet span from the next one if available
                next_arrival = self._ppg_packets[1][0] if len(self._ppg_packets) > 1 else arrival + 0.040
                span = next_arrival - arrival
            else:
                span = arrival - prev_arrival
            n = len(samples)
            # distribute samples evenly so the last one lands at `arrival`
            step = span / n if n else 0.0
            start = arrival - span
            for k, v in enumerate(samples):
                t_ms = int((start + (k + 1) * step) * 1000)
                rows.append((t_ms, v))
            prev_arrival = arrival
        # de-dup t_ms collisions by nudging
        seen = set()
        cleaned: list[tuple[int, int]] = []
        for t_ms, v in rows:
            while t_ms in seen:
                t_ms += 1
            seen.add(t_ms)
            cleaned.append((t_ms, v))
        if cleaned:
            try:
                db.insert_ppg(self.sid, cleaned)
            except Exception as e:
                log.exception("ppg flush failed: %s", e)


async def find_oximeter() -> object | None:
    """Active scan; return a BLEDevice if a Choicemmed oximeter is advertising."""
    devs = await BleakScanner.discover(timeout=SCAN_DURATION_S)
    for d in devs:
        if d.name and d.name.startswith(NAME_PREFIX):
            return d
    return None


async def record_session(dev, shutdown: asyncio.Event, max_duration_s: float | None) -> bool:
    """Connect, record until the device disconnects, shutdown fires, or max-duration elapses."""
    started_at = dt.datetime.now().isoformat(timespec="seconds")
    t0 = time.monotonic()
    sid = db.open_session(started_at, dev.address, dev.name or "")
    log.info("session %d START %s @ %s", sid, dev.name, dev.address)

    rec = SessionRecorder(sid, t0)
    stop = asyncio.Event()
    flush_task: asyncio.Task | None = None
    deadline_task: asyncio.Task | None = None
    shutdown_task: asyncio.Task | None = None
    success = False

    def on_disc(_client):
        log.info("session %d device disconnected", sid)
        stop.set()

    async def watch_shutdown():
        await shutdown.wait()
        stop.set()

    async def watch_deadline():
        await asyncio.sleep(max_duration_s)
        log.info("session %d max-duration reached", sid)
        stop.set()

    try:
        async with BleakClient(dev, disconnected_callback=on_disc, timeout=20.0) as client:
            await client.start_notify(FFF1, rec.on_notify)
            flush_task = asyncio.create_task(rec.flusher(stop))
            shutdown_task = asyncio.create_task(watch_shutdown())
            if max_duration_s:
                deadline_task = asyncio.create_task(watch_deadline())
            log.info("session %d streaming", sid)
            await stop.wait()
            try:
                await client.stop_notify(FFF1)
            except Exception:
                pass
        success = True
    except BleakError as e:
        log.warning("session %d bleak error: %s", sid, e)
    except Exception as e:
        log.exception("session %d unexpected: %s", sid, e)
    finally:
        stop.set()
        for t in (flush_task, deadline_task, shutdown_task):
            if t and not t.done():
                t.cancel()
                try:
                    await t
                except (asyncio.CancelledError, Exception):
                    pass
        ended_at = dt.datetime.now().isoformat(timespec="seconds")
        duration_s = time.monotonic() - t0
        rec.finalize()
        db.close_session(sid, ended_at, duration_s)
        n_ppg = sum(len(s) for _, s in rec._ppg_packets)
        log.info("session %d END  duration=%.1fs  ppg_samples=%d", sid, duration_s, n_ppg)
        # Phase-2 analysis: run in a thread so we don't block the scan loop.
        # Skip very short sessions — HRV needs ≥ ~20 s of clean signal.
        if duration_s >= 20:
            try:
                from app import analysis
                await asyncio.to_thread(analysis.analyze_session, sid)
            except Exception as e:
                log.exception("session %d analysis failed: %s", sid, e)
    return success


async def main(once: bool = False, max_duration_s: float | None = None):
    db.init()
    log.info("oxi recorder up — watching for %s*", NAME_PREFIX)
    shutdown = asyncio.Event()

    # signal handlers
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        try:
            loop.add_signal_handler(sig, shutdown.set)
        except NotImplementedError:
            pass  # Windows

    while not shutdown.is_set():
        try:
            dev = await find_oximeter()
        except Exception as e:
            log.warning("scan failed: %s", e)
            await asyncio.sleep(SCAN_INTERVAL_S)
            continue
        if dev is None:
            # interruptible sleep
            try:
                await asyncio.wait_for(shutdown.wait(), timeout=SCAN_INTERVAL_S)
            except asyncio.TimeoutError:
                pass
            continue
        await record_session(dev, shutdown, max_duration_s)
        if once:
            return
        # short backoff so the adapter has time to release
        try:
            await asyncio.wait_for(shutdown.wait(), timeout=2.0)
        except asyncio.TimeoutError:
            pass


def run(argv=None):
    ap = argparse.ArgumentParser(description="Choicemmed oximeter recorder daemon")
    ap.add_argument("--once", action="store_true", help="record one session then exit")
    ap.add_argument("--max-duration", type=float, default=None,
                    help="cap each session at N seconds (default: until device disconnects)")
    ap.add_argument("--debug", action="store_true")
    args = ap.parse_args(argv)

    logging.basicConfig(
        format="%(asctime)s  %(levelname)-5s  %(message)s",
        datefmt="%H:%M:%S",
        level=logging.DEBUG if args.debug else logging.INFO,
    )

    try:
        asyncio.run(main(once=args.once, max_duration_s=args.max_duration))
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    run()
