"""Wire protocol of the JBL / Haoke / XiongQi 8-channel car DSP.

Recovered by static analysis of XiongQiDSPToolDll.dll (v2.8.2) and the
decompiled .NET front end. Nothing here comes from running the vendor code.

Serial link: CH340 USB-UART, 115200 baud, 8 data bits, no parity, 1 stop bit.

PC -> DSP frame:   A5 5A | LEN | HI | CMD | DATA... | CHK
DSP -> PC frame:   5A A5 | LEN | HI | CMD | DATA... | CHK

    LEN = len(DATA) + 3        (total frame length is LEN + 3)
    HI  = high byte of a 16-bit address, always 0 for normal commands
    CHK = (HI + CMD + sum(DATA)) & 0xFF

Session start (vendor DLL, confirmed on a real JBL unit 2026-12-10):
    1. PC sends CONNECT (0x28) with data [0x00, 0x01]
    2. DSP echoes CONNECT [00 01] (it echoes every command as an ack) and
       sends MCU_VERSION (0x27) [type, version], e.g. [02 8f]. Type 2 is the
       8-channel unit; the vendor app treats types 1 and 3 as 6-channel.
    3. For type 2 or 3, PC sends LINK_COMPLETE (0x04) [0x00, 0x01]
       (McuAskVersionAdr handler in the DLL). Older firmware may instead
       send LINK_COMPLETE [x, 1] by itself straight after CONNECT.
    4. DSP answers LINK_COMPLETE; the DLL stores data[1] as the link state
       and sends REQUEST_PARAMETERS (0x24) [0x00, 0x01].
    While idle the DSP streams MCU_STATUS (0x54) [00 00] about every 20 ms
    and AMP_STATUS (0x46) about once a second.
    4. DSP streams its state back, one frame per setting, using the
       same command numbers as the setters below.
    5. The state comes in 4 pages. After each page the DSP sends 0x24
       [x, page]. The vendor DLL then asks for the same page once more and,
       after the second ack, for the next page, up to page 4
       (ProcessMCUSendPC "McuAckCurUiIdParameterAdr" handler).

On-device preset slots ("scenes" in the vendor code), all confirmed from
the vendor DLL (SetManagerPreset / SetSavePreset / SetDeletePreset /
SetCurScene / SetSceneName) and the .NET front end (MainWindow.cs):
    recall slot N     0x06 [0x00, N]       DSP acks 0x06 [0x00, N] and sends the slot's settings
    save to slot N    0x07 [0x00, N]       DSP saves its live settings, acks 0x07
    delete slot N     0x08 [0x00, N]       DSP acks 0x08
    slot map          0x45 [hi, lo]        16-bit "which slots hold something" map. Slots 1-8 are
                                           bits 0-7 of hi, slots 9-10 bits 0-1 of lo. The PC owns
                                           it: after a save/delete ack it sets/clears the bit and
                                           writes the map back. The DSP reports it with the state.
    slot name         0x51 [N, chars...]   up to 10 ANSI characters, no padding, both directions
N counts from 1. The vendor code allows 10 slots; JBL units show 8.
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

NUM_PRESET_SLOTS = 8       # what JBL units use
MAX_PRESET_SLOTS = 10      # what the protocol can address
PRESET_NAME_MAX = 10
NUM_PARAM_PAGES = 4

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
    MCU_VERSION = 0x27        # DSP -> PC [type, version] after CONNECT
    CONNECT = 0x28
    SPDIF_MIX = 0x33
    CUR_SCENE = 0x45
    AMP_STATUS = 0x46
    POWER_ON_TIME = 0x47
    POWER_OFF_TIME = 0x48
    RESET_TO_FACTORY = 0x49
    SCENE_NAME = 0x51
    MCU_STATUS = 0x54         # DSP -> PC about every 20 ms; the DLL just stores data[1]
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


def amp_reading(data: bytes) -> Optional[tuple]:
    """Supply voltage and temperature from an AMP_STATUS payload.

    The JBL app shows both. Byte 0 is taken as tenths of a volt and byte 2
    as a signed Celsius value. Compare a live reading with the JBL app
    before trusting the scaling.
    """
    if not data or len(data) < 3:
        return None
    temp = data[2] - 256 if data[2] > 127 else data[2]
    return data[0] / 10.0, temp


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


# Model names the vendor app shows for each MCU type (App.getModel). Types 1
# and 3 are 6-channel units; this app is built for the 8-channel ones.
MODEL_NAMES = {1: "MSDP", 2: "DSP 4086", 3: "DSP 2544", 4: "DSP 4425"}
SIX_CHANNEL_TYPES = (1, 3)


def model_name(mcu_type) -> str:
    return MODEL_NAMES.get(mcu_type, f"unknown type {mcu_type}")


def link_complete_frame() -> bytes:
    """PC's half of the link-up, sent after the DSP reports its type/version."""
    return build_frame(Cmd.LINK_COMPLETE, [0x00, 0x01])


# Frames the DSP sends by itself all the time. Logged only when they change.
CHATTY_CMDS = frozenset({0x54, 0x46})


def request_parameters_frame(page: int = 1) -> bytes:
    return build_frame(Cmd.REQUEST_PARAMETERS, [0x00, page & 0xFF])


# ---------------------------------------------------------- preset slots

def _check_slot(slot: int) -> None:
    if not 1 <= slot <= MAX_PRESET_SLOTS:
        raise ValueError(f"preset slot must be 1..{MAX_PRESET_SLOTS}, got {slot}")


def recall_preset_frame(slot: int) -> bytes:
    _check_slot(slot)
    return build_frame(Cmd.MANAGER_PRESET, [0x00, slot])


def save_preset_frame(slot: int) -> bytes:
    _check_slot(slot)
    return build_frame(Cmd.SAVE_PRESET, [0x00, slot])


def delete_preset_frame(slot: int) -> bytes:
    _check_slot(slot)
    return build_frame(Cmd.DELETE_PRESET, [0x00, slot])


def slot_bit(slot: int) -> int:
    """Bit of the 16-bit slot map (vendor MainWindow.SetSceneStatusToMcu)."""
    _check_slot(slot)
    return slot - 1 + 8 if slot <= 8 else slot - 9


def slot_map_with(mask: int, slot: int, used: bool) -> int:
    b = 1 << slot_bit(slot)
    return (mask | b) if used else (mask & ~b & 0xFFFF)


def slot_used(mask: int, slot: int) -> bool:
    return bool(mask >> slot_bit(slot) & 1)


def slot_map_frame(mask: int) -> bytes:
    return build_frame(Cmd.CUR_SCENE, u16(mask & 0xFFFF))


def clean_preset_name(name: str) -> str:
    raw = (name or "").encode("ascii", "replace")[:PRESET_NAME_MAX]
    return raw.replace(b"\x00", b"").decode("ascii").strip()


def preset_name_frame(slot: int, name: str) -> bytes:
    _check_slot(slot)
    return build_frame(Cmd.SCENE_NAME, bytes([slot]) + clean_preset_name(name).encode("ascii"))


def parse_preset_name(data: bytes):
    """0x51 payload -> (slot, name), or None."""
    if len(data) < 1 or not 1 <= data[0] <= MAX_PRESET_SLOTS:
        return None
    name = bytes(data[1:1 + PRESET_NAME_MAX]).split(b"\x00")[0].decode("latin-1").strip()
    return data[0], name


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
    return highpass_channels_frame(ch_mask(ch), freq)


def lowpass_frame(ch: int, freq: int) -> bytes:
    return lowpass_channels_frame(ch_mask(ch), freq)


def highpass_channels_frame(mask: int, freq: int) -> bytes:
    return build_frame(Cmd.HIGHPASS_FREQ, bytes([mask & 0xFF]) + u16(eq_freq_clamp(freq)))


def lowpass_channels_frame(mask: int, freq: int) -> bytes:
    return build_frame(Cmd.LOWPASS_FREQ, bytes([mask & 0xFF]) + u16(eq_freq_clamp(freq)))


def highpass_slope_frame(ch: int, slope_db: int) -> bytes:
    return highpass_slope_channels_frame(ch_mask(ch), slope_db)


def lowpass_slope_frame(ch: int, slope_db: int) -> bytes:
    return lowpass_slope_channels_frame(ch_mask(ch), slope_db)


def highpass_slope_channels_frame(mask: int, slope_db: int) -> bytes:
    return build_frame(Cmd.HIGHPASS_SLOPE, [mask & 0xFF, 0, slope_to_index(slope_db)])


def lowpass_slope_channels_frame(mask: int, slope_db: int) -> bytes:
    return build_frame(Cmd.LOWPASS_SLOPE, [mask & 0xFF, 0, slope_to_index(slope_db)])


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
