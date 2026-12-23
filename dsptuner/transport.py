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
    hwid: str = ""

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
        found.append(PortInfo(dev, p.description or "", p.vid, p.pid, likely, p.hwid or ""))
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
    """A real serial port, opened the way the vendor DLL opens it: 115200 8N1,
    no flow control, buffers purged.

    The port settings are applied once. pyserial re-sends the whole port
    configuration (SetCommState on Windows, tcsetattr on macOS) every time
    its ``timeout`` is assigned, and the old reader assigned it on every
    50 ms poll while the main thread was writing. On Windows' CH340 driver
    that re-programs the UART many times a second and can lose the DSP's
    reply, so the timeout is now fixed and reads loop to their deadline.
    """

    READ_SLICE_S = 0.05

    def __init__(self, device: str, dtr: bool = True, rts: bool = True):
        import serial

        ser = serial.Serial()
        ser.port = device
        ser.baudrate = P.BAUD_RATE
        ser.bytesize = 8
        ser.parity = "N"
        ser.stopbits = 1
        ser.timeout = self.READ_SLICE_S
        ser.write_timeout = 1.0
        ser.xonxoff = ser.rtscts = ser.dsrdtr = False
        ser.dtr = dtr          # applied as part of open, no extra line toggles
        ser.rts = rts
        ser.open()
        self._ser = ser
        self.device = device
        try:
            ser.reset_input_buffer()
            ser.reset_output_buffer()
        except Exception:  # pragma: no cover
            pass

    def describe(self) -> str:
        s = self._ser
        return (f"{self.device} {s.baudrate} {s.bytesize}{s.parity}{s.stopbits} "
                f"DTR={'on' if s.dtr else 'off'} RTS={'on' if s.rts else 'off'}")

    def set_lines(self, dtr: bool, rts: bool) -> None:
        self._ser.dtr = dtr
        self._ser.rts = rts

    def write(self, data: bytes) -> None:
        self._ser.write(data)
        self._ser.flush()

    def read(self, timeout: float) -> bytes:
        deadline = time.monotonic() + timeout
        while True:
            waiting = self._ser.in_waiting
            chunk = self._ser.read(waiting or 1)
            if chunk:
                more = self._ser.in_waiting
                return chunk + (self._ser.read(more) if more else b"")
            if time.monotonic() >= deadline:
                return b""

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
        self._put(f"{self._stamp()} {direction} {raw.hex(' ')}  {note}".rstrip())

    def note(self, text: str) -> None:
        """A plain-text line, e.g. which port settings a connect attempt used."""
        self._put(f"{self._stamp()} -- {text}")

    @staticmethod
    def _stamp() -> str:
        t = time.time()
        return time.strftime('%H:%M:%S', time.localtime(t)) + f".{int(t * 1000) % 1000:03d}"

    def _put(self, line: str) -> None:
        self.lines.append(line)
        del self.lines[:-2000]
        if self._fh:
            self._fh.write(line + "\n")
            self._fh.flush()

    def close(self) -> None:
        if self._fh:
            self._fh.close()


# How long the vendor DLL waits for the DSP to echo a command before re-sending
# it (CSerial::WritePort in XiongQiDSPToolDll.dll). Everything else: 1 s.
ACK_TIMEOUTS_S = {P.Cmd.MANAGER_PRESET: 12.0, P.Cmd.SAVE_PRESET: 8.0, P.Cmd.DELETE_PRESET: 8.0,
                  P.Cmd.UPLOAD_PRESET: 8.0, P.Cmd.REQUEST_PARAMETERS: 8.0, P.Cmd.RESET_TO_FACTORY: 15.0,
                  P.Cmd.SPEAKER_ASSIGN: 3.0}
# The vendor mixer window waits 350 ms between mix commands.
MIN_GAP_S = {P.Cmd.ANALOG_MIX: 0.35, P.Cmd.DIGITAL_MIX: 0.35}


class TxJob:
    """One queued command. ``wait()`` returns True once the DSP echoed it."""

    def __init__(self, raw: bytes, ack_timeout: Optional[float], key=None):
        self.raw = raw
        frames = list(P.iter_frames(raw))
        self.frame = frames[0] if frames else None
        self.ack_timeout = ack_timeout
        self.key = key
        self.acked = False
        self.done = threading.Event()

    def wait(self, timeout: Optional[float] = None) -> bool:
        self.done.wait(timeout)
        return self.acked


class Link:
    """Owns a transport, runs a reader thread, parses frames and delivers them.

    Commands that change the DSP go through ``submit``: one at a time, each
    waiting for the DSP's echo like the vendor DLL does (it keeps exactly one
    command pending, matches the echo on command + first two data bytes and
    re-sends once the timeout above passes).
    """

    def __init__(self, transport: Transport, on_frame: Optional[Callable[[P.Frame], None]] = None,
                 traffic: Optional[TrafficLog] = None):
        self.transport = transport
        self.on_frame = on_frame
        self.traffic = traffic or TrafficLog()
        self._parser = P.FrameParser()
        self._frames: "queue.Queue[P.Frame]" = queue.Queue()
        self._stop = threading.Event()
        self._seen_frame = False
        self._last_chatty: dict = {}
        self._chatty_repeats: dict = {}
        self.mcu_type: Optional[int] = None
        self.mcu_version: Optional[int] = None
        self._lock = threading.Lock()
        self.last_rx = time.monotonic()
        self.heartbeats = 0
        self.unacked_in_a_row = 0
        self._expect = None
        self._ack_event = threading.Event()
        self._txq: "queue.Queue[TxJob]" = queue.Queue()
        self._queued: dict = {}
        self._qlock = threading.Lock()
        self._outstanding = 0          # queued or in flight
        self.unconfirmed = 0           # commands given up on since the link opened
        self._settled = threading.Condition()
        self._thread = threading.Thread(target=self._run, name="dsp-reader", daemon=True)
        self._thread.start()
        self._tx_thread = threading.Thread(target=self._tx_run, name="dsp-writer", daemon=True)
        self._tx_thread.start()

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
            # Until the first good frame, every byte the DSP sends is logged as it
            # arrives, even if it does not parse, so first contact is never silent.
            if not self._seen_frame:
                self.traffic.add("rx", chunk, "raw bytes")
            bad = self._parser.bad_checksums
            frames = self._parser.feed(chunk)
            if self._parser.bad_checksums != bad:
                if self._seen_frame:
                    self.traffic.add("rx", chunk, "raw bytes")
                self.traffic.note(f"{self._parser.bad_checksums - bad} frame(s) with a bad checksum dropped")
            if frames:
                self._seen_frame = True
                self.last_rx = time.monotonic()
            for frame in frames:
                if frame.cmd in P.CHATTY_CMDS and self._last_chatty.get(frame.cmd) == frame.data:
                    self._chatty_repeats[frame.cmd] = self._chatty_repeats.get(frame.cmd, 0) + 1
                else:
                    if frame.cmd in P.CHATTY_CMDS:
                        self._last_chatty[frame.cmd] = frame.data
                        n = self._chatty_repeats.pop(frame.cmd, 0)
                        if n:
                            self.traffic.note(f"(previous {frame.name()} repeated {n} more times)")
                    self.traffic.add("RX", P.build_frame(frame.cmd, frame.data, frame.hi, P.RX_HEADER), str(frame))
                if frame.cmd in P.CHATTY_CMDS:
                    self.heartbeats += 1
                exp = self._expect
                if exp is not None and frame.cmd == exp[0] and bytes(frame.data[:2]) == exp[1]:
                    self._ack_event.set()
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

    def submit(self, raw: bytes, ack_timeout: Optional[float] = None, key=None) -> TxJob:
        """Queue a command for the DSP. With ``key``, a still-queued command with
        the same key is replaced (slider drags send only the latest value)."""
        job = TxJob(raw, ack_timeout, key)
        with self._qlock:
            if key is not None and key in self._queued:
                old = self._queued[key]
                old.raw, old.frame = job.raw, job.frame
                return old
            if key is not None:
                self._queued[key] = job
        with self._settled:
            self._outstanding += 1
        self._txq.put(job)
        return job

    def _finish(self, job: TxJob) -> None:
        with self._settled:
            self._outstanding -= 1
            if not job.acked:
                self.unconfirmed += 1
            self._settled.notify_all()
        job.done.set()

    def _tx_run(self) -> None:
        last_cmd_at: dict = {}
        while not self._stop.is_set():
            try:
                job = self._txq.get(timeout=0.2)
            except queue.Empty:
                continue
            with self._qlock:
                if job.key is not None:
                    self._queued.pop(job.key, None)
            f = job.frame
            if f is None or not self.alive:
                self._finish(job)
                continue
            gap = MIN_GAP_S.get(f.cmd, 0.0) - (time.monotonic() - last_cmd_at.get(f.cmd, 0.0))
            if gap > 0:
                time.sleep(gap)
            timeout = job.ack_timeout if job.ack_timeout is not None else ACK_TIMEOUTS_S.get(f.cmd, 1.0)
            for attempt in (1, 2):
                self._ack_event.clear()
                self._expect = (f.cmd, bytes(f.data[:2]))
                try:
                    self.send(job.raw)
                except Exception as exc:
                    self.traffic.note(f"write failed: {exc}")
                    break
                if self._ack_event.wait(timeout):
                    job.acked = True
                    break
                self.traffic.note(f"no echo for {f} after {timeout:g} s"
                                  + (", sending it again" if attempt == 1 else ", giving up on it"))
            self._expect = None
            last_cmd_at[f.cmd] = time.monotonic()
            self.unacked_in_a_row = 0 if job.acked else self.unacked_in_a_row + 1
            if self.unacked_in_a_row == 3:
                self.traffic.note("the DSP has not confirmed the last 3 commands")
            self._finish(job)

    @property
    def pending(self) -> int:
        """Commands still queued or waiting for the DSP's echo."""
        return self._outstanding

    def idle(self) -> bool:
        return self._outstanding == 0

    def settle(self, timeout: float) -> bool:
        """Wait until every queued command was sent and answered (or given up on)."""
        deadline = time.monotonic() + timeout
        with self._settled:
            while self._outstanding:
                left = deadline - time.monotonic()
                if left <= 0 or not self.alive:
                    return False
                self._settled.wait(min(left, 0.2))
        return True

    def wait_for(self, cmd, timeout: float) -> Optional[P.Frame]:
        deadline = time.monotonic() + timeout
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return None
            try:
                f = self._frames.get(timeout=remaining)
            except queue.Empty:
                return None
            if f.cmd == cmd or (isinstance(cmd, (set, frozenset, tuple)) and f.cmd in cmd):
                return f

    def drain(self) -> None:
        while not self._frames.empty():
            self._frames.get_nowait()

    # Line settings tried in order. The vendor DLL leaves DTR/RTS at the driver's
    # defaults, which we cannot read back, so if the first try gets nothing we
    # go through the other combinations. Some DSP boards wire these lines to the
    # MCU's reset or boot pins, so after a change we give the DSP time to boot.
    LINE_PLANS = ((True, True), (False, False), (True, False), (False, True))

    def handshake(self, retries: int = 5, timeout: float = 0.6,
                  progress: Optional[Callable[[str], None]] = None) -> bool:
        """CONNECT, wait for LINK_COMPLETE, then ask for the full state.

        Like the vendor DLL, any LINK_COMPLETE reply counts (it stores data[1]
        as the link state and asks for the settings straight away).
        """
        plans = [None]
        if hasattr(self.transport, "set_lines"):
            plans += list(self.LINE_PLANS[1:])
        for n, plan in enumerate(plans, start=1):
            if plan is not None:
                dtr, rts = plan
                self.traffic.note(f"no answer yet: trying DTR={'on' if dtr else 'off'} RTS={'on' if rts else 'off'}")
                if progress:
                    progress(f"Trying again with different USB line settings ({n} of {len(plans)}) …")
                try:
                    self.transport.set_lines(dtr, rts)
                except Exception as exc:
                    self.traffic.note(f"could not change lines: {exc}")
                    continue
                time.sleep(0.3)
            elif hasattr(self.transport, "describe"):
                self.traffic.note("opened " + self.transport.describe())
            for _ in range(retries if plan is None else max(3, retries)):
                if not self.alive:
                    self.traffic.note("port stopped working (unplugged?)")
                    return False
                self.drain()
                self.send(P.connect_frame())
                if self._finish_link(timeout):
                    return True
        if self.mcu_type is not None and self.alive:
            # The DSP is talking but never confirmed the link. Asking for the
            # settings is read-only, so try it once and see if pages arrive.
            self.traffic.note("DSP reported its version but never sent LINK_COMPLETE; "
                              "trying a settings request anyway")
            self.drain()
            self.send(P.request_parameters_frame())
            deadline = time.monotonic() + 2.0
            while time.monotonic() < deadline:
                try:
                    f = self._frames.get(timeout=max(0.0, deadline - time.monotonic()))
                except queue.Empty:
                    break
                if f.cmd not in P.CHATTY_CMDS and f.cmd not in (P.Cmd.MCU_VERSION, P.Cmd.CONNECT):
                    self.traffic.note(f"settings started arriving ({f}); continuing")
                    return True
        self.traffic.note("no LINK_COMPLETE reply to any connect attempt")
        return False

    def _finish_link(self, timeout: float) -> bool:
        """After CONNECT: follow the DSP through to an open link.

        Firmware seen on a JBL unit echoes CONNECT, then sends MCU_VERSION
        [type, version]; the vendor DLL then sends LINK_COMPLETE [00 01] and the
        DSP answers with LINK_COMPLETE. Older firmware may send LINK_COMPLETE
        straight away. Either way, any LINK_COMPLETE from the DSP opens the link.
        """
        deadline = time.monotonic() + timeout
        sent_link = 0
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return False
            f = self.wait_for({P.Cmd.LINK_COMPLETE, P.Cmd.MCU_VERSION}, remaining)
            if f is None:
                return False
            if f.cmd == P.Cmd.LINK_COMPLETE:
                self.traffic.note(f"DSP answered (link state {f.data[1] if len(f.data) > 1 else '?'})")
                self.send(P.request_parameters_frame())
                return True
            # MCU_VERSION
            self.mcu_type = f.data[0] if f.data else None
            self.mcu_version = f.data[1] if len(f.data) > 1 else None
            if sent_link < 3:
                if sent_link == 0:
                    self.traffic.note(f"DSP type {self.mcu_type}, firmware {self.mcu_version}; "
                                      "confirming the link like the vendor app")
                    if self.mcu_type not in (2, 3):
                        self.traffic.note("note: the vendor app only confirms the link for types 2 and 3")
                self.send(P.link_complete_frame())
                sent_link += 1
                # The DSP answers within ~20 ms; give it a fresh window.
                deadline = max(deadline, time.monotonic() + timeout)

    def close(self) -> None:
        self._stop.set()
        self._thread.join(timeout=1)
        self._tx_thread.join(timeout=1)
        self.transport.close()
        self.traffic.close()
