"""Command-line helpers for a first hardware check.

    python -m dsptuner.cli ports              list serial ports (DSP adapter first)
    python -m dsptuner.cli probe [PORT]       connect, read all settings, save a USB log
"""
from __future__ import annotations

import argparse
import sys
import time

from .device import DspDevice
from .transport import Link, SerialTransport, TrafficLog, list_ports


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="dsptuner")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("ports")
    pr = sub.add_parser("probe")
    pr.add_argument("port", nargs="?")
    pr.add_argument("--log", default="dsp-usb-log.txt")
    a = ap.parse_args(argv)

    ports = list_ports()
    if a.cmd == "ports":
        for p in ports:
            print(p.label())
        if not ports:
            print("No serial ports found. Is the DSP powered and plugged in?")
        return 0

    port = a.port or next((p.device for p in ports if p.likely_dsp), None)
    if not port:
        print("Could not find the DSP's USB adapter. Pass the port name, e.g. /dev/cu.usbserial-1410 or COM3.")
        return 1
    print(f"Opening {port} at 115200 baud …")
    traffic = TrafficLog(a.log)
    for p in ports:
        traffic.note(f"port {p.device}: {p.description} [{p.hwid}]")
    dev = DspDevice(Link(SerialTransport(port), traffic=traffic))
    ok = dev.connect(progress=print)
    print("Handshake:", "OK" if ok else "no answer")
    end = time.time() + 6.0
    while time.time() < end and not dev.params_complete:
        time.sleep(0.1)
    print("Settings download:", "all 4 pages" if dev.params_complete else "incomplete (see the log)")
    st = dev.state
    print(f"Master volume {st.main_volume_db:+.1f} dB")
    for i, c in enumerate(st.channels, start=1):
        eq = sum(1 for b in c.eq if b.gain_db)
        print(f"CH{i}: level {c.level_db:+.1f} dB, delay {c.delay_ms:.2f} ms, HP {c.hp_freq} Hz/{c.hp_slope}, "
              f"LP {c.lp_freq} Hz/{c.lp_slope}, {'inverted' if c.inverted else 'normal'}, {eq} EQ bands active")
    used = [s for s in dev.slots() if s.used]
    if not dev.slot_map_seen:
        print("Preset slots: the DSP did not report its slot list")
    else:
        print("Preset slots:", ", ".join(f"{s.slot} {s.label}{' (playing)' if s.active else ''}" for s in used)
              if used else "all empty")
    if dev.unknown_frames:
        print(f"{len(dev.unknown_frames)} frames not yet understood (kept in the log)")
    dev.close()
    print(f"USB log saved to {a.log}")
    return 0 if ok else 2


if __name__ == "__main__":
    sys.exit(main())
