#!/usr/bin/env python3
"""
oxi.py — live SpO2 / HR / PI stream from Choicemmed MD300CN358R over BLE.

usage:
  oxi.py                  # pretty print
  oxi.py --csv out.csv    # also append CSV: ts_iso,spo2,hr,bars,pi
  oxi.py --mac AA:BB:..   # override MAC (default discovers by name)

Status frame layout on char FFF1 (13 bytes):
  off  bytes  meaning
  0    3e     sync ('>')
  1    XX     SpO2 (%)              uint8
  2    00     reserved (hi byte of SpO2)
  3    YY     HR (BPM)              uint8
  4    00     reserved (hi byte of HR)
  5    ZZ     signal-bars (0..7)
  6    20     constant (' ')
  7-10 00..   reserved
  11   PP     PI*10 (perfusion idx, e.g. 0x6F => 11.1%)
  12   f0     terminator
"""
import argparse
import asyncio
import csv
import datetime as dt
import sys
from bleak import BleakClient, BleakScanner

DEFAULT_NAME_PREFIX = "MD300CN"
FFF1 = "0000fff1-0000-1000-8000-00805f9b34fb"


def decode(buf: bytes):
    if len(buf) == 13 and buf[0] == 0x3E and buf[12] == 0xF0:
        return {
            "spo2": buf[1],
            "hr": buf[3],
            "bars": buf[5],
            "pi": buf[11] / 10.0,
        }
    return None  # waveform / unknown


async def find_device(mac):
    """
    Always do an active scan so BlueZ has a fresh advertisement cached.
    Connecting by raw MAC without a recent scan reliably raises
    BleakDeviceNotFoundError on BlueZ once the cache has aged out.
    """
    print(f"[*] scanning (8s){' for '+mac if mac else f' for {DEFAULT_NAME_PREFIX}*'}",
          file=sys.stderr, flush=True)
    devs = await BleakScanner.discover(timeout=8.0)
    for d in devs:
        if mac and d.address.upper() == mac.upper():
            return d
        if not mac and d.name and d.name.startswith(DEFAULT_NAME_PREFIX):
            print(f"[+] found {d.name} @ {d.address}", file=sys.stderr)
            return d
    sys.exit(f"[!] device not seen in scan (powered on? finger inserted?)")


async def run(mac, csv_path):
    dev = await find_device(mac)
    csv_w = None
    csv_fh = None
    if csv_path:
        csv_fh = open(csv_path, "a", newline="")
        csv_w = csv.writer(csv_fh)
        if csv_fh.tell() == 0:
            csv_w.writerow(["ts_iso", "spo2", "hr", "bars", "pi"])

    def cb(_h, data: bytearray):
        v = decode(bytes(data))
        if not v:
            return
        ts = dt.datetime.now().isoformat(timespec="seconds")
        bar = "█" * v["bars"] + "·" * (7 - v["bars"])
        print(f"{ts}  SpO2 {v['spo2']:3d}%  HR {v['hr']:3d} bpm  "
              f"PI {v['pi']:4.1f}%  [{bar}]")
        if csv_w:
            csv_w.writerow([ts, v["spo2"], v["hr"], v["bars"], v["pi"]])
            csv_fh.flush()

    async with BleakClient(dev) as client:
        print(f"[+] connected to {dev.address}", file=sys.stderr, flush=True)
        print("[!] NOT FOR MEDICAL USE — hobby/research tool, output is not "
              "clinically validated. Do not use for diagnosis or treatment.",
              file=sys.stderr, flush=True)
        await client.start_notify(FFF1, cb)
        try:
            while True:
                await asyncio.sleep(3600)
        except (KeyboardInterrupt, asyncio.CancelledError):
            pass
        finally:
            try:
                await client.stop_notify(FFF1)
            except Exception:
                pass
            if csv_fh:
                csv_fh.close()


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--mac", help="device MAC (skip discovery)")
    ap.add_argument("--csv", help="append readings to CSV file")
    args = ap.parse_args()
    try:
        asyncio.run(run(args.mac, args.csv))
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
