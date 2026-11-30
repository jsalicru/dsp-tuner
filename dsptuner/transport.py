"""Serial transport and port discovery.

The vendor DLL opens \\\\.\\COM1, COM2, ... in turn and waits on each one.
Bluetooth virtual COM ports (including the ones Parallels passes through
from a Mac) can block that open for a long time, which is why the vendor
app only works in airplane mode. Here we pick the port by its USB ID and
never touch Bluetooth ports.
"""
from __future__ import annotations

import logging
import sys
import queue
import threading
import time
from dataclasses import dataclass
from typing import Callable, List, Optional

from . import protocol as P

log = logging.getLogger(__name__)

WCH_VID = 0x1A86                      # WinChipHead, maker of CH340/CH341
WCH_PIDS = {0x7523, 0x5523, 0x7522, 0x55D4, 0x55D3, 0x55D2, 0x5512}


@dataclass
class PortInfo:
    device: str
    description: str
    vid: Optional[int]
    pid: Optional[int]
    likely_dsp: bool

    def label(self) -> str:
        tag = "  (DSP USB adapter)" if self.likely_dsp else ""
        return f"{self.device} - {self.description}{tag}"


def _is_bluetooth(device: str, description: str) -> bool:
    text = f"{device} {description}".lower()
    return "bluetooth" in text or "bthmodem" in text or "-bt" in text or "rfcomm" in text


def list_ports() -> List[PortInfo]:
    """All serial ports except Bluetooth ones, CH340 adapters first."""
    from serial.tools import list_ports as lp

    found: List[PortInfo] = []
    for p in lp.comports():
        if _is_bluetooth(p.device, p.description or ""):
            continue
        # macOS lists every paired Bluetooth gadget (headsets, speakers) and a debug console
        # as /dev/cu.<name> with no USB IDs; none of those can be the DSP.
        if sys.platform == "darwin" and p.vid is None and "usb" not in p.device.lower():
            continue
        dev = p.device
        # On macOS prefer the call-out device (cu.*) over the dial-in one (tty.*)
        if dev.startswith("/dev/tty.") and any(q.device == dev.replace("/dev/tty.", "/dev/cu.") for q in lp.comports()):
            continue
        likely = (p.vid == WCH_VID and (p.pid in WCH_PIDS or p.pid is None)) or \
            any(s in dev.lower() for s in ("wchusbserial", "usbserial")) or "ch340" in (p.description or "").lower()
        found.append(PortInfo(dev, p.description or "", p.vid, p.pid, likely))
    found.sort(key=lambda x: (not x.likely_dsp, x.device))
    return found


class Transport:
    """Byte pipe interface shared by the real serial port and the simulator."""

    def write(self, data: bytes) -> None:
        raise NotImplementedError

    def read(self, timeout: float) -> bytes:
        raise NotImplementedError

    def close(self) -> None:
        pass


class SerialTransport(Transport):
    def __init__(self, device: str):
        import serial

        self._ser = serial.Serial(device, P.BAUD_RATE, bytesize=8, parity="N", stopbits=1,
                                  timeout=0.05, write_timeout=1.0)
        self.device = device

    def write(self, data: bytes) -> None:
        self._ser.write(data)

    def read(self, timeout: float) -> bytes:
        self._ser.timeout = timeout
        first = self._ser.read(1)
        if not first:
            return b""
        return first + self._ser.read(self._ser.in_waiting)

    def close(self) -> None:
        try:
            self._ser.close()
        except Exception:  # pragma: no cover
            pass


class TrafficLog:
    """Hex log of every frame both ways, so a capture from real hardware can be
    shared and used to confirm or fix the protocol tables."""

    def __init__(self, path: Optional[str] = None):
        self.path = path
        self.lines: List[str] = []
        self._fh = open(path, "a", encoding="utf-8") if path else None

    def add(self, direction: str, raw: bytes, note: str = "") -> None:
        line = f"{time.strftime('%H:%M:%S')} {direction} {raw.hex(' ')}  {note}".rstrip()
        self.lines.append(line)
        del self.lines[:-2000]
        if self._fh:
            self._fh.write(line + "\n")
            self._fh.flush()

    def close(self) -> None:
        if self._fh:
            self._fh.close()


class Link:
    """Owns a transport, runs a reader thread, parses frames and delivers them."""

    def __init__(self, transport: Transport, on_frame: Optional[Callable[[P.Frame], None]] = None,
                 traffic: Optional[TrafficLog] = None):
        self.transport = transport
        self.on_frame = on_frame
        self.traffic = traffic or TrafficLog()
        self._parser = P.FrameParser()
        self._frames: "queue.Queue[P.Frame]" = queue.Queue()
        self._stop = threading.Event()
        self._lock = threading.Lock()
        self._thread = threading.Thread(target=self._run, name="dsp-reader", daemon=True)
        self._thread.start()

    def _run(self) -> None:
        while not self._stop.is_set():
            try:
                chunk = self.transport.read(0.05)
            except Exception as exc:  # port unplugged
                log.warning("serial read failed: %s", exc)
                self._stop.set()
                break
            if not chunk:
                continue
            for frame in self._parser.feed(chunk):
                self.traffic.add("RX", P.build_frame(frame.cmd, frame.data, frame.hi, P.RX_HEADER), str(frame))
                self._frames.put(frame)
                if self.on_frame:
                    try:
                        self.on_frame(frame)
                    except Exception:  # pragma: no cover
                        log.exception("frame handler failed")

    @property
    def alive(self) -> bool:
        return not self._stop.is_set()

    def send(self, raw: bytes, pace: float = 0.0) -> None:
        with self._lock:
            note = ", ".join(str(f) for f in P.iter_frames(raw))
            self.traffic.add("TX", raw, note)
            self.transport.write(raw)
            if pace:
                time.sleep(pace)

    def wait_for(self, cmd: int, timeout: float) -> Optional[P.Frame]:
        deadline = time.monotonic() + timeout
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return None
            try:
                f = self._frames.get(timeout=remaining)
            except queue.Empty:
                return None
            if f.cmd == cmd:
                return f

    def drain(self) -> None:
        while not self._frames.empty():
            self._frames.get_nowait()

    def handshake(self, retries: int = 5, timeout: float = 0.6) -> bool:
        """CONNECT, wait for LINK_COMPLETE, then ask for the full state."""
        for _ in range(retries):
            self.drain()
            self.send(P.connect_frame())
            f = self.wait_for(P.Cmd.LINK_COMPLETE, timeout)
            if f is not None and len(f.data) >= 2 and f.data[1] == 1:
                self.send(P.request_parameters_frame())
                return True
        return False

    def close(self) -> None:
        self._stop.set()
        self._thread.join(timeout=1)
        self.transport.close()
        self.traffic.close()
