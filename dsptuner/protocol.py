"""Wire protocol of the JBL / Haoke / XiongQi 8-channel car DSP.

Recovered by static analysis of XiongQiDSPToolDll.dll (v2.8.2) and the
decompiled .NET front end. Nothing here comes from running the vendor code.

Serial link: CH340 USB-UART, 115200 baud, 8 data bits, no parity, 1 stop bit.

PC -> DSP frame:   A5 5A | LEN | HI | CMD | DATA... | CHK
DSP -> PC frame:   5A A5 | LEN | HI | CMD | DATA... | CHK

    LEN = len(DATA) + 3        (total frame length is LEN + 3)
    HI  = high byte of a 16-bit address, always 0 for normal commands
    CHK = (HI + CMD + sum(DATA)) & 0xFF

Session start (what the vendor DLL does on each port it tries):
    1. PC sends CONNECT (0x28) with data [0x00, 0x01]
    2. DSP answers LINK_COMPLETE (0x04) with data [x, 1]
    3. PC sends REQUEST_PARAMETERS (0x24) with data [0x00, 0x01]
    4. DSP streams its whole state back, one frame per setting, using the
       same command numbers as the setters below.
"""
from __future__ import annotations

from dataclasses import dataclass
from enum import IntEnum
from typing import Iterator, List, Optional, Sequence

TX_HEADER = b"\xA5\x5A"
RX_HEADER = b"\x5A\xA5"
BAUD_RATE = 115200

NUM_OUTPUTS = 8
NUM_ANALOG_INPUTS = 6
NUM_DIGITAL_INPUTS = 2
NUM_GEQ_BANDS = 21   # sent with Cmd.OUT_EQ_A ("InEq" in vendor code)
NUM_PEQ_BANDS = 10   # sent with Cmd.OUT_EQ_B ("ChEq" in vendor code)
NUM_EQ_BANDS = NUM_GEQ_BANDS + NUM_PEQ_BANDS

# Value ranges taken from the vendor UI code.
EQ_FREQ_MIN, EQ_FREQ_MAX = 20, 20000
EQ_GAIN_MIN_DB, EQ_GAIN_MAX_DB = -15.0, 10.0
EQ_Q_MIN, EQ_Q_MAX = 0.1, 10.0
DELAY_RAW_MAX = 1200                 # vendor MAXDELAY
DELAY_CM_PER_RAW = 415.0 / DELAY_RAW_MAX
SPEED_OF_SOUND_CM_S = 34300.0
DELAY_S_PER_RAW = DELAY_CM_PER_RAW / SPEED_OF_SOUND_CM_S   # about 10.08 microseconds
SLOPES_DB_OCT = (6, 12, 18, 24, 30, 36, 42, 48)            # index sent on the wire
INPUT_SOURCES = ("HI", "HI1", "HI2", "LOW", "BLUETOOTH")

DEFAULT_GEQ_FREQS = (20, 25, 31, 40, 50, 63, 80, 100, 125, 160, 200, 250, 315,
                     400, 500, 630, 800, 1000, 1250, 1600, 2000)
DEFAULT_PEQ_FREQS = (2500, 3150, 4000, 5000, 6300, 8000, 10000, 12500, 16000, 20000)
DEFAULT_EQ_FREQS = DEFAULT_GEQ_FREQS + DEFAULT_PEQ_FREQS


class Cmd(IntEnum):
    MAIN_VOLUME = 0x00
    MUTE = 0x01
    SUB_LEVEL = 0x02
    INPUT_SOURCE = 0x03
    LINK_COMPLETE = 0x04
    INPUT_LEVEL = 0x05
    MANAGER_PRESET = 0x06
    SAVE_PRESET = 0x07
    DELETE_PRESET = 0x08
    UPLOAD_PRESET = 0x09
    EXT_CONTROL_SWITCH = 0x0A
    MAX_INPUT_LEVEL = 0x0B
    MAX_OUTPUT_LEVEL = 0x0C
    SPEAKER_ASSIGN = 0x0D
    ANALOG_MIX = 0x0E
    DIGITAL_MIX = 0x0F
    OUT_EQ_B = 0x10          # 10 upper bands of an output EQ
    OUT_EQ_A = 0x11          # 21 lower bands of an output EQ
    COPY_PARAMETER = 0x12
    FILTER_MODE = 0x13
    HIGHPASS_SLOPE = 0x14
    HIGHPASS_FREQ = 0x15
    LOWPASS_SLOPE = 0x16
    LOWPASS_FREQ = 0x17
    CH_MUTE = 0x18
    CH_PHASE = 0x19
    CH_DELAY = 0x1A
    CH_DISTANCE = 0x1B
    CH1_LEVEL = 0x1C          # CH1..CH8 levels are 0x1C..0x23
    REQUEST_PARAMETERS = 0x24
    CUR_EQ_PARAMETER = 0x25
    CUR_CH_FILTER = 0x26
    CONNECT = 0x28
    SPDIF_MIX = 0x33
    CUR_SCENE = 0x45
    AMP_STATUS = 0x46
    POWER_ON_TIME = 0x47
    POWER_OFF_TIME = 0x48
    RESET_TO_FACTORY = 0x49
    SCENE_NAME = 0x51
    ALL_SLOPE_AND_FREQ = 0x56
    INPUT_SRC_PERCENT = 0x57


def ch_level_cmd(ch: int) -> int:
    _check_ch(ch)
    return Cmd.CH1_LEVEL + ch - 1


def checksum(hi: int, cmd: int, data: bytes) -> int:
    return (hi + cmd + sum(data)) & 0xFF


def build_frame(cmd: int, data: Sequence[int] = b"", hi: int = 0, header: bytes = TX_HEADER) -> bytes:
    data = bytes(data)
    if len(data) > 252:
        raise ValueError("payload too long")
    return header + bytes([len(data) + 3, hi & 0xFF, cmd & 0xFF]) + data + bytes([checksum(hi, cmd, data)])


@dataclass(frozen=True)
class Frame:
    cmd: int
    data: bytes
    hi: int = 0
    from_dsp: bool = True

    def name(self) -> str:
        try:
            return Cmd(self.cmd).name
        except ValueError:
            if Cmd.CH1_LEVEL <= self.cmd < Cmd.CH1_LEVEL + 8:
                return f"CH{self.cmd - Cmd.CH1_LEVEL + 1}_LEVEL"
            return f"0x{self.cmd:02X}"

    def __str__(self) -> str:
        return f"{self.name()} [{self.data.hex(' ')}]"


class FrameParser:
    """Incremental parser. Feed raw serial bytes; iterate complete frames.

    Accepts both header orders, like the vendor DLL (A5 5A is used by the
    DSP only while in firmware upgrade mode).
    """

    def __init__(self) -> None:
        self._buf = bytearray()
        self.bad_checksums = 0

    def feed(self, chunk: bytes) -> List[Frame]:
        self._buf += chunk
        out: List[Frame] = []
        while True:
            frame = self._next()
            if frame is None:
                break
            out.append(frame)
        return out

    def _next(self) -> Optional[Frame]:
        buf = self._buf
        while len(buf) >= 2:
            if bytes(buf[:2]) in (RX_HEADER, TX_HEADER):
                break
            del buf[0]
        if len(buf) < 6:
            return None
        length = buf[2]
        if length < 3:
            del buf[:2]
            return self._next()
        total = length + 3
        if len(buf) < total:
            return None
        raw = bytes(buf[:total])
        hi, cmd, data, chk = raw[3], raw[4], raw[5:-1], raw[-1]
        if checksum(hi, cmd, data) != chk:
            self.bad_checksums += 1
            del buf[:2]
            return self._next()
        del buf[:total]
        return Frame(cmd=cmd, data=data, hi=hi, from_dsp=raw[:2] == RX_HEADER)


def iter_frames(raw: bytes) -> Iterator[Frame]:
    yield from FrameParser().feed(raw)


# ---------------------------------------------------------------- encoders

def _check_ch(ch: int) -> None:
    if not 1 <= ch <= NUM_OUTPUTS:
        raise ValueError(f"output channel must be 1..{NUM_OUTPUTS}, got {ch}")


def ch_mask(*channels: int) -> int:
    m = 0
    for ch in channels:
        _check_ch(ch)
        m |= 1 << (ch - 1)
    return m


def mask_channels(mask: int) -> List[int]:
    return [i + 1 for i in range(NUM_OUTPUTS) if mask & (1 << i)]


def u16(v: int) -> bytes:
    v = int(v)
    if not 0 <= v <= 0xFFFF:
        raise ValueError(v)
    return bytes([(v >> 8) & 0xFF, v & 0xFF])


def level_db_to_raw(db: float) -> int:
    """Main volume / channel level: raw = (60 + dB) * 2  (0.5 dB steps)."""
    return max(0, min(255, int(round((60.0 + db) * 2.0))))


def level_raw_to_db(raw: int) -> float:
    return raw / 2.0 - 60.0


def eq_gain_to_raw(db: float) -> int:
    db = max(EQ_GAIN_MIN_DB, min(EQ_GAIN_MAX_DB, db))
    return int(round(db * 10)) + 150


def eq_gain_from_raw(raw: int) -> float:
    return (raw - 150) / 10.0


def eq_q_to_raw(q: float) -> int:
    return max(1, min(100, int(round(q * 10))))


def eq_freq_clamp(f: float) -> int:
    return max(EQ_FREQ_MIN, min(EQ_FREQ_MAX, int(round(f))))


def delay_seconds_to_raw(seconds: float) -> int:
    return max(0, min(DELAY_RAW_MAX, int(round(seconds / DELAY_S_PER_RAW))))


def delay_raw_to_seconds(raw: int) -> float:
    return raw * DELAY_S_PER_RAW


def slope_to_index(db_per_oct: int) -> int:
    return SLOPES_DB_OCT.index(db_per_oct)


def single(cmd: int, value: int) -> bytes:
    """Setters that take one byte use payload [0x00, value]."""
    return build_frame(cmd, [0, value & 0xFF])


def connect_frame() -> bytes:
    return build_frame(Cmd.CONNECT, [0x00, 0x01])


def request_parameters_frame() -> bytes:
    return build_frame(Cmd.REQUEST_PARAMETERS, [0x00, 0x01])


def eq_band_frame(ch_mask_value: int, band: int, freq: float, gain_db: float, q: float,
                  eq_type: int = 0, shelf_q: int = 0) -> bytes:
    """band is 1..31 across the whole output EQ; split onto the two commands."""
    if not 1 <= band <= NUM_EQ_BANDS:
        raise ValueError(band)
    if band <= NUM_GEQ_BANDS:
        cmd, wire_band = Cmd.OUT_EQ_A, band
    else:
        cmd, wire_band = Cmd.OUT_EQ_B, band - NUM_GEQ_BANDS
    payload = bytes([ch_mask_value, wire_band]) + u16(eq_freq_clamp(freq)) + u16(eq_gain_to_raw(gain_db)) \
        + bytes([shelf_q & 0xFF, eq_q_to_raw(q), eq_type & 0xFF])
    return build_frame(cmd, payload)


def three(cmd: int, ch: int, a: int, b: int) -> bytes:
    return build_frame(cmd, [ch_mask(ch), a & 0xFF, b & 0xFF])


def phase_frame(ch: int, inverted: bool) -> bytes:
    return three(Cmd.CH_PHASE, ch, 0, 1 if inverted else 0)


def mute_frame(ch: int, muted: bool) -> bytes:
    return three(Cmd.CH_MUTE, ch, 0, 1 if muted else 0)


def delay_frame(ch: int, raw: int) -> bytes:
    raw = max(0, min(DELAY_RAW_MAX, int(raw)))
    return build_frame(Cmd.CH_DELAY, bytes([ch_mask(ch)]) + u16(raw))


def highpass_frame(ch: int, freq: int) -> bytes:
    return build_frame(Cmd.HIGHPASS_FREQ, bytes([ch_mask(ch)]) + u16(eq_freq_clamp(freq)))


def lowpass_frame(ch: int, freq: int) -> bytes:
    return build_frame(Cmd.LOWPASS_FREQ, bytes([ch_mask(ch)]) + u16(eq_freq_clamp(freq)))


def highpass_slope_frame(ch: int, slope_db: int) -> bytes:
    return three(Cmd.HIGHPASS_SLOPE, ch, 0, slope_to_index(slope_db))


def lowpass_slope_frame(ch: int, slope_db: int) -> bytes:
    return three(Cmd.LOWPASS_SLOPE, ch, 0, slope_to_index(slope_db))


def filter_mode_frame(ch: int, mode: int) -> bytes:
    return three(Cmd.FILTER_MODE, ch, 0, mode)


def ch_level_frame(ch: int, db: float) -> bytes:
    return single(ch_level_cmd(ch), level_db_to_raw(db))


def analog_mix_frame(out_ch: int, percents: Sequence[int]) -> bytes:
    if len(percents) != NUM_ANALOG_INPUTS:
        raise ValueError("need 6 input percentages")
    p = [max(0, min(100, int(x))) for x in percents]
    if sum(p) > 100:
        raise ValueError("vendor firmware expects the inputs feeding one output to total at most 100%")
    return build_frame(Cmd.ANALOG_MIX, bytes([ch_mask(out_ch)] + p))


def digital_mix_frame(out_ch: int, percents: Sequence[int]) -> bytes:
    if len(percents) != NUM_DIGITAL_INPUTS:
        raise ValueError("need 2 input percentages")
    p = [max(0, min(100, int(x))) for x in percents]
    return build_frame(Cmd.DIGITAL_MIX, bytes([ch_mask(out_ch)] + p))
