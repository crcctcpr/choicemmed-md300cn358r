#!/usr/bin/env python3
"""
Subscribe to every notify/indicate characteristic on the Choicemmed
MD300CN358R and log timestamped frames.  Keeps your finger on the
sensor for ~60s; output goes to captures/notify_<ts>.log
"""
import asyncio
import os
import sys
import time
from pathlib import Path
from bleak import BleakClient

# Set your device's BLE address here, or export OXI_MAC=AA:BB:CC:DD:EE:FF
# Find it with:  python3 scripts/oxi.py   (it prints the address it discovers)
MAC = os.environ.get("OXI_MAC", "AA:BB:CC:DD:EE:FF")

NOTIFY_CHARS = [
    "0000fff0-0000-1000-8000-00805f9b34fb",  # indicate
    "0000fff1-0000-1000-8000-00805f9b34fb",  # notify  ← prime suspect
    "0000fff3-0000-1000-8000-00805f9b34fb",  # write/notify
    "0000fff4-0000-1000-8000-00805f9b34fb",  # write/indicate
    "43680004-6365-6d6d-6564-000001000000",  # vendor notify
    "00002a2b-0000-1000-8000-00805f9b34fb",  # current time
    "00002a19-0000-1000-8000-00805f9b34fb",  # battery
]

DURATION = int(sys.argv[1]) if len(sys.argv) > 1 else 60

out_dir = Path(__file__).resolve().parent.parent / "captures"
out_dir.mkdir(exist_ok=True)
log_path = out_dir / f"notify_{int(time.time())}.log"


async def main():
    log = open(log_path, "w")
    t0 = time.time()

    def make_cb(uuid_short):
        def cb(_handle, data: bytearray):
            ts = time.time() - t0
            hexs = data.hex()
            line = f"{ts:8.3f}  {uuid_short:>4}  len={len(data):2d}  {hexs}"
            print(line)
            log.write(line + "\n")
            log.flush()
        return cb

    async with BleakClient(MAC) as client:
        print(f"[+] connected mtu={client.mtu_size}")
        for uuid in NOTIFY_CHARS:
            short = uuid.split("-")[0][-4:].upper()
            try:
                await client.start_notify(uuid, make_cb(short))
                print(f"[+] subscribed {short}")
            except Exception as e:
                print(f"[!] {short}: {e}")
        print(f"[*] capturing {DURATION}s → {log_path}")
        await asyncio.sleep(DURATION)
        for uuid in NOTIFY_CHARS:
            try:
                await client.stop_notify(uuid)
            except Exception:
                pass
    log.close()
    print(f"[+] saved {log_path}")


asyncio.run(main())
