# oxi — Choicemmed MD300CN358R BLE Pulse Oximeter Toolkit

> Reverse-engineered Bluetooth Low Energy toolkit for the **Choicemmed MD300CN358R**
> fingertip pulse oximeter. Stream **SpO₂ / heart rate / perfusion index** and the raw
> **PPG (photoplethysmograph)** waveform on Linux/macOS/Windows — no vendor app — and run
> an offline **heart-rate-variability (HRV)** + respiration pipeline over a local web
> dashboard.

![Choicemmed MD300CN358R — BLE fingertip pulse oximeter](docs/img/device.svg)

![Python](https://img.shields.io/badge/python-3.10%2B-blue)
![Platform](https://img.shields.io/badge/platform-Linux%20%7C%20macOS%20%7C%20Windows-lightgrey)
![BLE](https://img.shields.io/badge/transport-Bluetooth%20LE-0a7bbb)
![License](https://img.shields.io/badge/license-MIT-green)
![Status](https://img.shields.io/badge/status-works%20on%20my%20machine-success)

**Keywords:** reverse engineering · Bluetooth Low Energy · BLE · GATT · protocol ·
interoperability · pulse oximeter · SpO2 · heart rate · PPG · photoplethysmography ·
HRV · heart rate variability · RMSSD · perfusion index · bleak · Python · maker · DIY.

---

> [!IMPORTANT]
> **I'm a hacker, not a doctor — and this is not medical advice.** This is an independent,
> for-fun reverse-engineering project for makers who want to build their own apps on top of
> cheap consumer hardware. The numbers it prints are **not** validated for diagnosis,
> treatment, or any clinical use. Don't make health decisions from this. See the full
> [Disclaimer](#disclaimer).

---

## Contents

- [Why](#why)
- [Features](#features)
- [Screenshots](#screenshots)
- [What you need](#what-you-need)
- [Install](#install)
- [Quick start](#quick-start)
- [Try it without the hardware](#try-it-without-the-hardware)
- [BLE protocol](#ble-protocol)
- [HRV / respiration analysis](#hrv--respiration-analysis)
- [Project layout](#project-layout)
- [Roadmap](#roadmap)
- [Contributing](#contributing)
- [Disclaimer](#disclaimer)
- [License](#license)

## Why

The MD300CN358R is a $20-ish fingertip oximeter that speaks BLE but only ships with a
closed mobile app. This project documents its GATT protocol and gives you the raw data —
including the **full-rate PPG waveform** the app never shows you — so you can log it, graph
it, and compute your own metrics locally. It's a fun hardware-RE exercise and a base for
custom self-tracking tools.

## Features

- 🩸 **Live vitals** — SpO₂, heart rate, perfusion index, signal quality, streamed to your terminal.
- 〰️ **Raw PPG capture** — the ~120 Hz photoplethysmograph waveform, decoded from the BLE notify stream.
- 🗄️ **Session recorder** — auto-detects the device, records to SQLite, finalizes on disconnect.
- 📊 **Local web dashboard** — Flask + Plotly, dark theme, per-session plots, tags, CSV export. Runs on `127.0.0.1`, nothing leaves your machine.
- ❤️ **HRV pipeline** — RMSSD / SDNN / pNN50 / mean HR from PPG-derived inter-beat intervals, plus respiration rate from the PI envelope.
- ✅ **Validated math** — the HRV stage ships with a synthetic ground-truth regression test.
- 🧪 **No-hardware mode** — generate synthetic captures to try the parser and dashboard with zero devices.

## Screenshots

| Dashboard | Session detail |
|---|---|
| ![Dashboard](docs/img/dashboard.png) | ![Session detail with HRV, PPG and tachogram](docs/img/session-detail.png) |

*(All values above are synthetic demo data, not a real person.)*

## What you need

- A **Choicemmed MD300CN358R** fingertip pulse oximeter (advertises over BLE as `MD300CN…`).
  Other MD300-family BLE units may share the protocol — reports welcome.
- A Bluetooth LE adapter (built-in or USB). On Linux this is **BlueZ**; macOS/Windows use
  their native stacks via [`bleak`](https://github.com/hbldh/bleak).
- Python 3.10+.

## Install

```sh
git clone https://github.com/crcctcpr/choicemmed-md300cn358r.git
cd choicemmed-md300cn358r
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
```

## Quick start

**Live vitals in the terminal** (auto-discovers by name, or pass `--mac`):

```sh
python3 scripts/oxi.py                 # pretty-print SpO2 / HR / PI
python3 scripts/oxi.py --csv out.csv   # also log a CSV
python3 scripts/oxi.py --mac AA:BB:CC:DD:EE:FF
```

**Web dashboard + session store:**

```sh
python3 -m app init          # create the local SQLite DB (one time)
python3 -m app server        # dashboard at http://127.0.0.1:5050
python3 -m app record        # BLE auto-detect recorder daemon (Ctrl-C to stop)
python3 -m app analyze --all # (re)compute HRV/RR for stored sessions
```

Put a finger in the oximeter, start `record`, and the session shows up on the dashboard
with vitals, the PPG waveform, detected beats, an IBI tachogram, and HRV cards.

## Try it without the hardware

Generate a synthetic capture in the device's exact wire format and feed it to the tools —
handy for development, CI, or just poking at the parser:

```sh
python3 scripts/make_sample_capture.py 30 captures/sample_notify.log
```

`captures/sample_notify.log` ships in the repo as a ready-made example.

## BLE protocol

All telemetry arrives as notifications on characteristic **`fff1`**
(`0000fff1-0000-1000-8000-00805f9b34fb`). **No write or handshake is required** — subscribe
and data flows once a finger is inserted. No pairing/bonding. Two frame types are
multiplexed on the same characteristic, distinguished by length.

### Status / vitals frame — 13 bytes, ~1 Hz

```
off  bytes  meaning
0    3e     sync ('>')
1    SS     SpO2 (%)               uint8   (byte 2 is the unused hi-byte, always 00)
3    HH     HR (BPM)               uint8   (byte 4 unused hi-byte, always 00)
5    BB     signal bars (0..7)
6    20     constant (space)
11   PP     PI*10 (perfusion idx)  uint8   e.g. 0x6F -> 11.1 %
12   f0     terminator
```

Example `3e 60 00 4c 00 03 20 00 00 00 00 6a f0` → SpO₂ 96 %, HR 76 bpm, PI 10.6 %.

### Raw PPG waveform — 16-byte frames, ~120 Hz

Each 16-byte notification is **self-contained**: a `0x01` start byte followed by **five**
samples of `[LO, HI, FLAG]` (3 bytes each), i.e. `1 + 5×3 = 16`. Each sample amplitude is
little-endian `uint16` (`LO | HI<<8`); the trailing `FLAG` byte is opaque (usually `0x01`,
occasionally `0x00`) — **do not key the parser on it.** Sample rate ≈ **120 Hz**
(24 packets/s × 5 samples). The `0x01` sits at a fixed offset in every packet, confirming
the data is framed, not a continuous byte stream.

> ⚠️ Gotcha that cost us a re-RE: an early 60 s capture had `FLAG = 0x01` for every sample,
> which made it *look* like per-sample `01 LO HI` triplets. It isn't — that interpretation
> drops 4 of every 5 samples once `FLAG` flips to `0x00`.

A full annotated GATT enumeration (device identifiers redacted) is in
[`captures/gatt_enum.txt`](captures/gatt_enum.txt). The vendor service base UUID
`43680000-6365-6d6d-6564-…` spells **"Choicemmed"** in ASCII.

## HRV / respiration analysis

`app/analysis.py`:

```
raw PPG (~120 Hz) -> resample 250 Hz -> 0.7-5 Hz Butterworth bandpass
  -> systolic peak detection -> inter-beat-interval (IBI) series
  -> reject impossible / ectopic beats, interpolate (no gap splice)
  -> RMSSD, SDNN, pNN50, mean HR
Respiration: PI series (1 Hz) -> detrend -> peak spacing -> breaths/min
```

### Validation

[`tests/hrv_validate.py`](tests/hrv_validate.py) builds a PPG signal from *known* injected
inter-beat intervals, runs it through the real pipeline, and asserts recovery against ground
truth (plus a formula check vs the canonical Task Force 1996 HRV definitions):

```sh
python3 tests/hrv_validate.py   # PASS/FAIL gate, exits non-zero on regression
```

Validated behaviour: mean HR/IBI recovered to **< 0.05 %**; RMSSD/SDNN within a few percent
across the HRV range. Two design choices the validator guards:

- **Resample at 250 Hz** — 100 Hz quantizes peak times to ±5 ms and inflates low-HRV RMSSD
  (~+24 %); 250 Hz cuts that to a few percent.
- **Interpolate rejected beats** rather than delete them, so the successive-difference
  series is never spliced across a gap.

> The synthetic test validates the *algorithm*, not the optical sensor. Comparing against a
> simultaneous ECG / chest-strap is the remaining step for clinically meaningful absolute
> numbers — and is out of scope here.

## Project layout

```
app/        Flask app: recorder, server, SQLite store, HRV analysis, templates
scripts/    oxi.py (live stream), capture.py (raw notify dump),
            make_sample_capture.py (synthetic data), plot_session.py
tests/      hrv_validate.py (synthetic ground-truth regression test)
captures/   redacted GATT enum + a synthetic sample capture
data/        SQLite session store is created here (gitignored — your data stays local)
docs/img/   screenshots + device illustration
```

## Roadmap

- [ ] Rolling baseline dashboard (weekly HR / HRV / PI trends)
- [ ] Morning-vs-evening and tag-stratified comparisons
- [ ] Protocol notes for sibling MD300 BLE models
- [ ] Optional ECG cross-validation harness

## Contributing

PRs and protocol reports welcome — see [CONTRIBUTING.md](CONTRIBUTING.md). The one hard rule:
**never commit real biometric data or device identifiers** (the `.gitignore` enforces it;
use the synthetic-capture generator instead).

## Disclaimer

This is an **independent, unofficial** reverse-engineering project for **personal,
educational and hobbyist** use. It is **not affiliated with, authorized by, or endorsed by
Choicemmed**, and all product names and trademarks belong to their respective owners.

**It is not a medical device and produces no clinically validated output.** I am a hacker
building tools for fun and to help other makers — **I am not a doctor and nothing here is
medical advice.** Do not use this software to diagnose, treat, monitor, or make any decision
about a health condition. If you have a health concern, talk to a qualified clinician and use
a properly regulated device. The reverse-engineered protocol details are provided as-is for
interoperability and research; you use this software entirely at your own risk (see
[LICENSE](LICENSE)).

The official product page for the device is on the
[Choicemmed website](https://global.choicemmed.com/) — refer to it (and the included manual)
for manufacturer specifications and a photo of the real unit.

## License

[MIT](LICENSE) © 2026 Carlos Cabrera. See also [NOTICE](NOTICE) for trademark,
non-clinical-use, and reverse-engineering statements.

---

> **Suggested GitHub topics** (Settings → Topics) for discoverability:
> `pulse-oximeter` `spo2` `ble` `bluetooth-low-energy` `reverse-engineering` `bleak`
> `ppg` `heart-rate-variability` `hrv` `photoplethysmography` `gatt` `protocol`
> `interoperability` `python` `flask` `choicemmed`
