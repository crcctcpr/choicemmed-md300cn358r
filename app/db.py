"""SQLite store for oximeter sessions.

Schema:
  sessions       — one row per recording, with aggregated metrics
  status_samples — 1 Hz readings (SpO2/HR/PI/bars) decoded from 13-B frames
  ppg_samples    — ~120 Hz raw PPG waveform values (uint16) for HRV analysis
  tags / session_tags — user-applied labels

PPG sample timestamps (t_ms from session start) are approximate: each 16-B
notify packet contains ~5 samples; per-sample t_ms is interpolated from
packet arrival times at the end of recording (see recorder.finalize_session).
"""
from __future__ import annotations

import json
import sqlite3
import statistics
from contextlib import contextmanager
from pathlib import Path
from typing import Iterable

DB_PATH = Path(__file__).resolve().parent.parent / "data" / "oxi.db"

SCHEMA = """
CREATE TABLE IF NOT EXISTS sessions (
  id              INTEGER PRIMARY KEY AUTOINCREMENT,
  started_at      TEXT NOT NULL,
  ended_at        TEXT,
  duration_s      REAL,
  device_mac      TEXT,
  device_name     TEXT,
  notes           TEXT DEFAULT '',
  -- aggregated metrics, filled at finalize:
  spo2_mean       REAL, spo2_min INTEGER, spo2_max INTEGER, spo2_median INTEGER,
  hr_mean         REAL, hr_min INTEGER, hr_max INTEGER, hr_median INTEGER, hr_stdev REAL,
  pi_mean         REAL, pi_min REAL, pi_max REAL,
  -- HRV (phase 2, filled by analysis pass):
  rmssd_ms        REAL,
  sdnn_ms         REAL,
  pnn50_pct       REAL,
  resp_rate_brpm  REAL,
  n_beats         INTEGER,
  mean_ibi_ms     REAL,
  analysis_version INTEGER,
  n_status        INTEGER DEFAULT 0,
  n_ppg           INTEGER DEFAULT 0,
  flags           TEXT DEFAULT '[]'
);

CREATE INDEX IF NOT EXISTS idx_sessions_started ON sessions(started_at);

CREATE TABLE IF NOT EXISTS status_samples (
  session_id INTEGER NOT NULL REFERENCES sessions(id) ON DELETE CASCADE,
  t_ms       INTEGER NOT NULL,
  spo2       INTEGER, hr INTEGER, bars INTEGER, pi REAL,
  PRIMARY KEY (session_id, t_ms)
);

CREATE TABLE IF NOT EXISTS ppg_samples (
  session_id INTEGER NOT NULL REFERENCES sessions(id) ON DELETE CASCADE,
  t_ms       INTEGER NOT NULL,
  value      INTEGER NOT NULL,
  PRIMARY KEY (session_id, t_ms)
);

CREATE TABLE IF NOT EXISTS tags (
  id   INTEGER PRIMARY KEY AUTOINCREMENT,
  name TEXT UNIQUE NOT NULL
);

CREATE TABLE IF NOT EXISTS session_tags (
  session_id INTEGER REFERENCES sessions(id) ON DELETE CASCADE,
  tag_id     INTEGER REFERENCES tags(id) ON DELETE CASCADE,
  PRIMARY KEY (session_id, tag_id)
);
"""


def connect() -> sqlite3.Connection:
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(DB_PATH, timeout=30.0)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute("PRAGMA journal_mode = WAL")
    return conn


def init():
    with connect() as c:
        c.executescript(SCHEMA)
        _migrate(c)


def _migrate(c):
    """Idempotent ALTERs for columns added after first DB creation."""
    cols = {r[1] for r in c.execute("PRAGMA table_info(sessions)").fetchall()}
    extra = [
        ("n_beats", "INTEGER"),
        ("mean_ibi_ms", "REAL"),
        ("analysis_version", "INTEGER"),
    ]
    for name, ty in extra:
        if name not in cols:
            c.execute(f"ALTER TABLE sessions ADD COLUMN {name} {ty}")


@contextmanager
def tx():
    c = connect()
    try:
        yield c
        c.commit()
    finally:
        c.close()


# ---------- writer side ----------

def open_session(started_at: str, mac: str, name: str) -> int:
    with tx() as c:
        cur = c.execute(
            "INSERT INTO sessions (started_at, device_mac, device_name) VALUES (?,?,?)",
            (started_at, mac, name),
        )
        return cur.lastrowid


def insert_status(session_id: int, rows: Iterable[tuple]):
    """rows: iterable of (t_ms, spo2, hr, bars, pi)"""
    with tx() as c:
        c.executemany(
            "INSERT OR IGNORE INTO status_samples (session_id, t_ms, spo2, hr, bars, pi) "
            "VALUES (?,?,?,?,?,?)",
            [(session_id, *r) for r in rows],
        )


def insert_ppg(session_id: int, rows: Iterable[tuple]):
    """rows: iterable of (t_ms, value)"""
    with tx() as c:
        c.executemany(
            "INSERT OR IGNORE INTO ppg_samples (session_id, t_ms, value) VALUES (?,?,?)",
            [(session_id, *r) for r in rows],
        )


def close_session(session_id: int, ended_at: str, duration_s: float):
    """Finalize: compute aggregate metrics from status_samples and persist."""
    with tx() as c:
        rows = c.execute(
            "SELECT spo2, hr, pi FROM status_samples WHERE session_id=? ORDER BY t_ms",
            (session_id,),
        ).fetchall()
        n_status = len(rows)
        n_ppg = c.execute(
            "SELECT COUNT(*) FROM ppg_samples WHERE session_id=?", (session_id,)
        ).fetchone()[0]

        agg = {"n_status": n_status, "n_ppg": n_ppg}
        if n_status:
            spo2 = [r["spo2"] for r in rows if r["spo2"]]
            hr = [r["hr"] for r in rows if r["hr"]]
            pi = [r["pi"] for r in rows if r["pi"] is not None]
            if spo2:
                agg.update(spo2_mean=statistics.mean(spo2), spo2_min=min(spo2),
                           spo2_max=max(spo2), spo2_median=int(statistics.median(spo2)))
            if hr:
                agg.update(hr_mean=statistics.mean(hr), hr_min=min(hr),
                           hr_max=max(hr), hr_median=int(statistics.median(hr)),
                           hr_stdev=statistics.stdev(hr) if len(hr) > 1 else 0.0)
            if pi:
                agg.update(pi_mean=statistics.mean(pi), pi_min=min(pi), pi_max=max(pi))

        fields = ["ended_at=?", "duration_s=?"] + [f"{k}=?" for k in agg]
        params = [ended_at, duration_s] + list(agg.values()) + [session_id]
        c.execute(f"UPDATE sessions SET {', '.join(fields)} WHERE id=?", params)


# ---------- reader side ----------

def list_sessions(limit: int = 200) -> list[sqlite3.Row]:
    with tx() as c:
        return c.execute(
            "SELECT s.*, "
            "  (SELECT GROUP_CONCAT(t.name) FROM session_tags st "
            "     JOIN tags t ON t.id=st.tag_id WHERE st.session_id=s.id) AS tag_csv "
            "FROM sessions s ORDER BY started_at DESC LIMIT ?",
            (limit,),
        ).fetchall()


def get_session(sid: int) -> sqlite3.Row | None:
    with tx() as c:
        return c.execute("SELECT * FROM sessions WHERE id=?", (sid,)).fetchone()


def get_status_samples(sid: int) -> list[sqlite3.Row]:
    with tx() as c:
        return c.execute(
            "SELECT t_ms, spo2, hr, bars, pi FROM status_samples "
            "WHERE session_id=? ORDER BY t_ms", (sid,)
        ).fetchall()


def get_ppg_samples(sid: int, limit: int | None = None) -> list[sqlite3.Row]:
    with tx() as c:
        q = "SELECT t_ms, value FROM ppg_samples WHERE session_id=? ORDER BY t_ms"
        if limit:
            q += f" LIMIT {int(limit)}"
        return c.execute(q, (sid,)).fetchall()


def get_tags_for(sid: int) -> list[str]:
    with tx() as c:
        rows = c.execute(
            "SELECT t.name FROM session_tags st JOIN tags t ON t.id=st.tag_id "
            "WHERE st.session_id=? ORDER BY t.name", (sid,)
        ).fetchall()
        return [r["name"] for r in rows]


def set_tags(sid: int, names: list[str]):
    names = [n.strip().lower() for n in names if n.strip()]
    with tx() as c:
        c.execute("DELETE FROM session_tags WHERE session_id=?", (sid,))
        for n in names:
            c.execute("INSERT OR IGNORE INTO tags (name) VALUES (?)", (n,))
            tid = c.execute("SELECT id FROM tags WHERE name=?", (n,)).fetchone()["id"]
            c.execute("INSERT OR IGNORE INTO session_tags (session_id, tag_id) VALUES (?,?)",
                      (sid, tid))


def set_notes(sid: int, notes: str):
    with tx() as c:
        c.execute("UPDATE sessions SET notes=? WHERE id=?", (notes, sid))


def delete_session(sid: int):
    with tx() as c:
        c.execute("DELETE FROM sessions WHERE id=?", (sid,))


def update_analysis(sid: int, res, rr_brpm: float | None, version: int):
    """Persist HRV metrics + respiratory rate computed by app.analysis."""
    d = res.as_db_dict()
    with tx() as c:
        c.execute(
            "UPDATE sessions SET n_beats=?, mean_ibi_ms=?, rmssd_ms=?, sdnn_ms=?, "
            "  pnn50_pct=?, resp_rate_brpm=?, analysis_version=? WHERE id=?",
            (d["n_beats"], d["mean_ibi_ms"], d["rmssd_ms"], d["sdnn_ms"],
             d["pnn50_pct"], rr_brpm, version, sid),
        )


def all_tags() -> list[str]:
    with tx() as c:
        return [r["name"] for r in c.execute("SELECT name FROM tags ORDER BY name").fetchall()]


if __name__ == "__main__":
    init()
    print(f"initialized {DB_PATH}")
