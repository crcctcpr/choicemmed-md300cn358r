"""Entry point: `python -m app {record|server|init}`."""
import sys

USAGE = """usage:
  python -m app init                       # create / migrate the SQLite DB
  python -m app record                     # BLE auto-detect recorder daemon
  python -m app record --once
  python -m app server                     # Flask UI on http://127.0.0.1:5050
  python -m app analyze --all              # (re)compute HRV/RR for all sessions
  python -m app analyze --missing          # only sessions without HRV
  python -m app analyze --session N
"""


def main():
    if len(sys.argv) < 2:
        sys.exit(USAGE)
    cmd = sys.argv[1]
    rest = sys.argv[2:]
    if cmd == "init":
        from app import db
        db.init()
        print(f"initialized {db.DB_PATH}")
    elif cmd == "record":
        from app import recorder
        recorder.run(rest)
    elif cmd == "server":
        from app import server
        server.main()
    elif cmd == "analyze":
        from app import analysis
        analysis.run(rest)
    else:
        sys.exit(USAGE)


if __name__ == "__main__":
    main()
