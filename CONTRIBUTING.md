# Contributing

Thanks for taking an interest! This is a hobby reverse-engineering project — PRs,
issues, and protocol notes for other Choicemmed / MD300-family devices are all
welcome.

## Ground rules

- **Never commit real biometric data.** No personal `oxi.db`, no `captures/notify_*.log`
  or `session_*.csv` from a real finger. The `.gitignore` already blocks these — keep it
  that way. Use `scripts/make_sample_capture.py` to generate synthetic test data instead.
- **Redact device identifiers.** Strip BLE MAC / BD_ADDR, serial numbers and `System ID`
  from any GATT dumps you paste (see `captures/gatt_enum.txt` for the placeholder style).
- **Don't write blind opcodes to the device.** `fff3` / `fff4` accept writes; fuzzing a
  medical device's command channel risks bricking it. Read-only by default.

## Dev setup

```sh
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
python3 tests/hrv_validate.py        # should print PASS and exit 0
```

## Before you open a PR

- Run `python3 tests/hrv_validate.py` — it's a regression gate on the HRV math.
- Keep changes focused; describe what device/firmware you tested against.
