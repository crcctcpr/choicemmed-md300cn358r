"""Flask web app — browse and study oximeter sessions."""
from __future__ import annotations

import csv
import datetime as dt
import io
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from app import db  # noqa: E402

from flask import (
    Flask, abort, jsonify, redirect, render_template,
    request, url_for, Response,
)

app = Flask(__name__, template_folder="templates", static_folder="static")


# ---------- helpers ----------

def _fmt_dt(s: str | None) -> str:
    if not s:
        return ""
    try:
        return dt.datetime.fromisoformat(s).strftime("%Y-%m-%d %H:%M")
    except Exception:
        return s


def _fmt_dur(s: float | None) -> str:
    if not s:
        return ""
    s = int(s)
    if s < 60:
        return f"{s}s"
    if s < 3600:
        return f"{s // 60}m {s % 60:02d}s"
    return f"{s // 3600}h {(s % 3600) // 60:02d}m"


app.jinja_env.filters["fdt"] = _fmt_dt
app.jinja_env.filters["fdur"] = _fmt_dur


# ---------- pages ----------

@app.route("/")
def dashboard():
    sessions = db.list_sessions(limit=10)
    return render_template("dashboard.html", sessions=sessions, page="dashboard")


@app.route("/sessions")
def sessions_list():
    sessions = db.list_sessions(limit=500)
    return render_template("sessions.html", sessions=sessions, page="sessions")


@app.route("/session/<int:sid>")
def session_detail(sid: int):
    s = db.get_session(sid)
    if not s:
        abort(404)
    status = db.get_status_samples(sid)
    ppg = db.get_ppg_samples(sid, limit=30000)
    tags = db.get_tags_for(sid)
    all_tags = db.all_tags()

    payload: dict = {
        "status": {
            "t":    [r["t_ms"] / 1000.0 for r in status],
            "spo2": [r["spo2"] for r in status],
            "hr":   [r["hr"]   for r in status],
            "pi":   [r["pi"]   for r in status],
        },
        "ppg": {
            "t":   [r["t_ms"] / 1000.0 for r in ppg],
            "val": [r["value"] for r in ppg],
        },
        "hrv": None,
    }
    if s["n_ppg"]:
        try:
            from app import analysis
            res = analysis.compute_hrv(sid)
            if res:
                # map peak times → y-values from the unfiltered samples for overlay
                t_map = payload["ppg"]["t"]
                y_map = payload["ppg"]["val"]
                peak_y = []
                if t_map:
                    arr_t = list(t_map); arr_y = list(y_map)
                    j = 0
                    for pt in res.peak_t_s:
                        while j + 1 < len(arr_t) and arr_t[j + 1] < pt:
                            j += 1
                        peak_y.append(arr_y[j])
                payload["hrv"] = {
                    "peak_t":  res.peak_t_s,
                    "peak_y":  peak_y,
                    "ibi_t":   res.ibi_t_s,
                    "ibi_ms":  res.ibi_ms,
                }
        except Exception as e:
            app.logger.exception("hrv compute failed: %s", e)

    return render_template(
        "session.html",
        s=s, tags=tags, all_tags=all_tags,
        payload_json=json.dumps(payload),
        page="sessions",
    )


@app.route("/session/<int:sid>/tags", methods=["POST"])
def update_tags(sid: int):
    raw = request.form.get("tags", "")
    names = [t.strip() for t in raw.split(",") if t.strip()]
    db.set_tags(sid, names)
    db.set_notes(sid, request.form.get("notes", ""))
    return redirect(url_for("session_detail", sid=sid))


@app.route("/session/<int:sid>/delete", methods=["POST"])
def delete_session(sid: int):
    db.delete_session(sid)
    return redirect(url_for("sessions_list"))


@app.route("/session/<int:sid>/csv")
def session_csv(sid: int):
    rows = db.get_status_samples(sid)
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(["t_s", "spo2", "hr", "bars", "pi"])
    for r in rows:
        w.writerow([f"{r['t_ms']/1000:.3f}", r["spo2"], r["hr"], r["bars"], r["pi"]])
    return Response(
        buf.getvalue(),
        mimetype="text/csv",
        headers={"Content-Disposition": f"attachment; filename=session_{sid}.csv"},
    )


# ---------- JSON API ----------

@app.route("/api/sessions")
def api_sessions():
    rows = [dict(r) for r in db.list_sessions(limit=500)]
    return jsonify(rows)


@app.route("/api/session/<int:sid>")
def api_session(sid: int):
    s = db.get_session(sid)
    if not s:
        abort(404)
    return jsonify({
        "session": dict(s),
        "tags": db.get_tags_for(sid),
        "status_samples": [dict(r) for r in db.get_status_samples(sid)],
    })


@app.route("/session/<int:sid>/analyze", methods=["POST"])
def reanalyze(sid: int):
    from app import analysis
    analysis.analyze_session(sid)
    return redirect(url_for("session_detail", sid=sid))


def main():
    db.init()
    app.run(host="127.0.0.1", port=5050, debug=False, use_reloader=False)


if __name__ == "__main__":
    main()
