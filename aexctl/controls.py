"""AE-X card controls, each built from the transfers Windows sends (USB captures of the Windows driver).

Every setter does what Windows does, in the same order, including the
read-modify-write reads. Values that no capture shows yet are labelled so.
set_input_source / set_mic_jack change one path byte each, which Nexus never does
alone (its switch is set_input_preset); they send only the path read + write.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from .transport import (
    ALC_REG_0103, ALC_REG_0322, ALC_REG_1700, CS_MUTE, CS_VOLUME, ESS_I2C_ADDR, ESS_REG_FILTER,
    ESS_REG_MUTE, ESS_WINDEX, FU_INPUT3, FU_MIC_REAR, FU_REAR_OUT, FW_DSD_MODE, FW_PATH,
    PATH_INPUTS_SEEN, REQ_ALC_READ, REQ_ALC_WRITE, REQ_FW_READ, REQ_FW_WRITE, REQ_I2C_SELECT,
    REQ_I2C_WRITE, RT_CLASS_OUT, RT_VENDOR_IN, RT_VENDOR_OUT, UAC2_CUR, ClassRequestUnavailable,
    Transport, TransportError,
)

# --- Digital Filter (ES9039Q2M reg 0x58 bits[2:0]) ---

@dataclass(frozen=True)
class Filter:
    value: int
    slug: str
    name: str          # ESS name, as Creative Nexus labels it
    captured: bool     # seen on the wire (c01, all 8 in c07 2026-12-05)


FILTERS = [
    Filter(0, "min-phase", "Minimum Phase", True),
    Filter(1, "lin-apod-fast", "Linear Phase Apodizing Fast Roll-Off", True),
    Filter(2, "lin-fast", "Linear Phase Fast Roll-Off", True),
    Filter(3, "lin-fast-low-ripple", "Linear Phase Fast Roll-Off Low-Ripple", True),
    Filter(4, "lin-slow", "Linear Phase Slow Roll-Off", True),
    Filter(5, "min-fast", "Minimum Phase Fast Roll-Off", True),
    Filter(6, "min-slow", "Minimum Phase Slow Roll-Off", True),
    Filter(7, "min-slow-low-disp", "Minimum Phase Slow Roll-Off Low Dispersion", True),
]
FILTER_MASK = 0x07


def parse_filter(text: str) -> Filter:
    t = text.strip().lower()
    for f in FILTERS:
        if t in (str(f.value), f.slug, f.name.lower()):
            return f
    raise ValueError(f"unknown filter {text!r}: use 0-7 or one of "
                     + ", ".join(f.slug for f in FILTERS))


# --- Jacks and inputs (firmware path command 6C/6D wIndex 6, 3 bytes) ---
# Re-decoded 2026-12-06 from c03, c14, c26b and Windows' endpoint lists:
#   byte0 = rear 3.5 mm jack: 1 Headphone, 0 Line-Out (RCA)
#   byte1 = source of input interface 3 (EP 0x84, clock 0x04, FU 0x1c):
#           0 S/PDIF in (optical), 1 analog Line-In
#   byte2 = rear mic jack mode: 0 Mic (interface 1, FU 0x1a), 1 line level
# Line-In and S/PDIF In share interface 3, so only one of them can be recorded at a time.
# Bytes 1-2 = 01 00 is in no capture (transport.PATH_INPUTS_SEEN) and is never sent.

REAR_JACK = {"lineout": 0, "headphone": 1}
INPUT_SOURCE = {"spdif": 0, "line": 1}     # byte1
MIC_JACK = {"mic": 0, "line": 1}           # byte2
# Nexus' Microphone / Line-In switch writes bytes 1-2 together (c03).
INPUT_PRESET = {"mic": b"\x00\x00", "line-in": b"\x01\x01"}


def path_seen(p: bytes) -> bool:
    """True for a 3-byte path state that the captures show."""
    return len(p) == 3 and p[0] in REAR_JACK.values() and bytes(p[1:]) in PATH_INPUTS_SEEN


@dataclass(frozen=True)
class PathState:
    """The 3 path bytes, decoded."""

    raw: bytes

    @property
    def rear_jack(self) -> str:
        return "headphone" if self.raw[0] == REAR_JACK["headphone"] else "lineout"

    @property
    def input_source(self) -> str:
        return "line" if self.raw[1] == INPUT_SOURCE["line"] else "spdif"

    @property
    def mic_jack(self) -> str:
        return "line" if self.raw[2] == MIC_JACK["line"] else "mic"

    @property
    def preset(self) -> str | None:
        """Nexus' name for bytes 1-2, or None for 00 01 (only Windows' resume leaves that)."""
        for name, b in INPUT_PRESET.items():
            if self.raw[1:] == b:
                return name
        return None

# --- Headphone Gain: no card command; the Windows driver rescales the FU30 volume ---
# Driver: v' = v * slope - offset, v in 1/256 dB; constants from the driver's .rdata,
# truncated toward zero (that matches c02's 0xd6f4 / 0xdeab exactly at v = -24 dB).
HP_GAIN = {
    "iem": (0.83529, 5376),    # -21.0 dB at 0 dB, 0.5 Vrms (captured, c02)
    "low": (0.90980, 2944),    # -11.5 dB at 0 dB, 1.5 Vrms (captured, c02); the driver's default
    "mid": (0.95294, 1536),    # -6.0 dB at 0 dB, 3 Vrms (captured, c07)
    "high": None,              # unchanged, 6 Vrms (captured, c02)
}
HP_GAIN_CAPTURED = {"iem": True, "low": True, "mid": True, "high": True}
BASE_DB_RANGE = (-100.0, 0.0)

# --- Rear volume in Line-Out mode: no curve (c21) ---
# Windows sends FU30 = dB x 256 exactly (ch1 + ch2) over the "Speakers" endpoint range
# -127.5..0 dB in 0.5 dB steps; the Line-In loop tracked it 1:1 down to -80 dB.
# The Headphone Gain curves above apply only in Headphone mode; High = this mapping.
LINEOUT_DB_RANGE = (-127.5, 0.0)
LINEOUT_DB_STEP = 0.5

# --- DSD mode (6C wIndex 0, 4 bytes, write only) ---
# byte0 = interface 4 (front panel), byte1 = interface 5 (rear ES9039 HP/RCA),
# byte2 = interface 6 (coax), byte3 unused; 0xff = leave that interface alone.
# Native DSD (byte = 1/2/3, then a 32-bit stream on the output's alt 3) is the only
# candidate DSD path: in the Line-In loop test (c08, 2026-12-05) DoP sent as PCM gave
# no music, so the card does not seem to decode DoP (pending an ear check). Creative's
# own ASIO driver converts native DSD to DoP (c08c) and never sends values 1-3.
DSD_OUTPUT_BYTE = {"front": 0, "rear": 1, "coax": 2}
DSD_MODES = {"pcm": 0, "dsd64": 1, "dsd128": 2, "dsd256": 3}
DSD_MAX = {"front": 2, "rear": 3, "coax": 0}   # front <= DSD128 (iface 4 caps at 192k); coax PCM only
DSD_RATE = {"dsd64": 88200, "dsd128": 176400, "dsd256": 352800}
DSD_PCM = {"front": "hw:AEX,0", "rear": "hw:AEX,1"}
DSD_IFACE = {"front": 4, "rear": 5}            # native DSD = this interface, alt 3 (32-bit)


def hp_gain_raw(gain: str, base_db: float) -> int:
    """FU30 volume (1/256 dB, signed) Windows would send for this gain at this volume."""
    if gain not in HP_GAIN:
        raise ValueError(f"unknown headphone gain {gain!r}: use iem, low, mid or high")
    lo, hi = BASE_DB_RANGE
    if not lo <= base_db <= hi:
        raise ValueError(f"base volume {base_db} dB out of range [{lo}, {hi}]")
    v = round(base_db * 256)
    k = HP_GAIN[gain]
    if k is None:
        return v
    slope, offset = k
    return int(v * slope) - offset


def hp_gain_db(gain: str, base_db: float) -> float:
    return hp_gain_raw(gain, base_db) / 256.0


def lineout_volume_raw(db: float) -> int:
    """FU30 volume (1/256 dB, signed) Windows sends for this volume in Line-Out mode: dB x 256."""
    lo, hi = LINEOUT_DB_RANGE
    if not lo <= db <= hi:
        raise ValueError(f"Line-Out volume {db} dB out of range [{lo}, {hi}]")
    steps = db / LINEOUT_DB_STEP
    if abs(steps - round(steps)) > 1e-9:
        raise ValueError(f"Line-Out volume {db} dB is not on Windows' {LINEOUT_DB_STEP} dB grid")
    return round(db * 256)


def check_dsd_mode(output: str, mode: str) -> int:
    """The DSD mode byte for this output, or ValueError if it is not allowed."""
    if output not in DSD_OUTPUT_BYTE:
        raise ValueError(f"unknown output {output!r}: use rear, front or coax")
    if mode not in DSD_MODES:
        raise ValueError(f"unknown DSD mode {mode!r}: use pcm, dsd64, dsd128 or dsd256")
    m = DSD_MODES[mode]
    if output == "coax" and m:
        raise ValueError("coax S/PDIF cannot carry native DSD: refused")
    if m > DSD_MAX[output]:
        raise ValueError(f"{output} output supports up to "
                         f"{[k for k, v in DSD_MODES.items() if v == DSD_MAX[output]][0]}: {mode} refused")
    return m


# --- Saved state (aex-ctl save / restore) ---

@dataclass(frozen=True)
class CardState:
    """What 'save' stores and 'restore' re-applies. None / absent = not saved, left alone.

    The card forgets its path bytes over S3 (it reads 00 00 00 after resume, c14) and
    Windows' own resume restores them wrong, so Linux keeps its own copy.
    """

    path: bytes | None = None                  # the 3 path bytes
    filter: int | None = None                  # ES9039 reg 0x58 bits[2:0]
    dsd: dict = field(default_factory=dict)    # output -> mode last set with aex-ctl (no read exists)


def check_state(s: CardState) -> None:
    if s.path is not None and not path_seen(bytes(s.path)):
        raise ValueError(f"saved path {bytes(s.path).hex(' ')} is not a state seen in any capture")
    if s.filter is not None and (isinstance(s.filter, bool) or s.filter not in range(len(FILTERS))):
        raise ValueError(f"saved filter {s.filter!r}: use 0-7")
    for output, mode in s.dsd.items():
        check_dsd_mode(output, mode)


class AEX:
    """The card-side controls. All I/O goes through ``transport``."""

    def __init__(self, transport: Transport) -> None:
        self.t = transport
        self.warnings: list[str] = []

    # ---- primitives (each exactly one captured request shape) ----

    def ess_read(self, reg: int) -> int:
        self.t.ctrl_out(RT_VENDOR_OUT, REQ_I2C_SELECT, ESS_I2C_ADDR, ESS_WINDEX, bytes([reg, 0]))
        r = self.t.ctrl_in(RT_VENDOR_IN, REQ_I2C_SELECT, ESS_I2C_ADDR, ESS_WINDEX, 2)
        if len(r) < 1:   # the card answers 1 byte although wLength is 2
            raise TransportError(f"ES9039 register 0x{reg:02x}: empty reply")
        return r[0]

    def ess_write(self, reg: int, val: int) -> None:
        self.t.ctrl_out(RT_VENDOR_OUT, REQ_I2C_WRITE, ESS_I2C_ADDR, ESS_WINDEX, bytes([reg, val & 0xFF]))

    def alc_read(self, reg: int) -> int:
        r = self.t.ctrl_in(RT_VENDOR_IN, REQ_ALC_READ, 0, reg, 1)
        if len(r) != 1:
            raise TransportError(f"ALC register 0x{reg:04x}: got {len(r)} bytes")
        return r[0]

    def alc_write(self, reg: int, val: int) -> None:
        self.t.ctrl_out(RT_VENDOR_OUT, REQ_ALC_WRITE, 0, reg, bytes([val & 0xFF]))

    def path_read(self) -> bytes:
        r = self.t.ctrl_in(RT_VENDOR_IN, REQ_FW_READ, 0, FW_PATH, 3)
        if len(r) != 3:
            raise TransportError(f"path read: got {len(r)} bytes, expected 3")
        return r

    def path_write(self, p: bytes) -> None:
        self.t.ctrl_out(RT_VENDOR_OUT, REQ_FW_WRITE, 0, FW_PATH, p)

    def fu_volume(self, unit: int, ch: int, raw: int) -> None:
        self.t.ctrl_out(RT_CLASS_OUT, UAC2_CUR, (CS_VOLUME << 8) | ch, unit << 8,
                        (raw & 0xFFFF).to_bytes(2, "little"))

    def fu_mute(self, unit: int, ch: int, on: int) -> None:
        self.t.ctrl_out(RT_CLASS_OUT, UAC2_CUR, (CS_MUTE << 8) | ch, unit << 8, bytes([on]))

    def _class(self, fn, *args, hint: str) -> bool:
        """Send a UAC2 class request; on Linux snd-usb-audio usually owns it (see transport)."""
        try:
            fn(*args)
            return True
        except ClassRequestUnavailable as e:
            msg = f"{e} Equivalent: {hint}"
            if msg not in self.warnings:
                self.warnings.append(msg)
            return False

    # ---- Digital Filter ----

    def get_filter(self) -> Filter:
        return FILTERS[self.ess_read(ESS_REG_FILTER) & FILTER_MASK]

    def set_filter(self, f: Filter | int | str) -> Filter:
        if not isinstance(f, Filter):
            f = parse_filter(str(f))
        cur = self.ess_read(ESS_REG_FILTER)
        self.ess_write(ESS_REG_FILTER, (cur & ~FILTER_MASK & 0xFF) | f.value)
        return f

    # ---- jacks ----

    def _path(self) -> bytearray:
        p = bytearray(self.path_read())
        if not path_seen(p):
            raise TransportError(f"path command reads {p.hex(' ')}: not a state seen in any capture; "
                                 "refusing to read-modify-write it")
        return p

    def get_path(self) -> PathState:
        return PathState(bytes(self._path()))

    def get_rear_jack(self) -> str:
        return self.get_path().rear_jack

    def get_input_source(self) -> str:
        return self.get_path().input_source

    def get_mic_jack(self) -> str:
        return self.get_path().mic_jack

    def get_input_preset(self) -> str | None:
        return self.get_path().preset

    def _muted_path_change(self, change) -> bytes:
        """c02 (rear jack) and c14 (resume): ESS 0x56 |= 3, ALC 0x0103 |= 0x30,
        path read-modify-write (``change`` edits the bytes read), ESS 0x56 &= ~3."""
        m = self.ess_read(ESS_REG_MUTE)
        self.ess_write(ESS_REG_MUTE, m | 0x03)
        try:
            # Windows ORs 0x30 in both directions (c02: c3 -> f3 for Line-Out too).
            # At stream start it writes 0x0103 back without 0x30 (c05: c3); meaning unknown.
            a = self.alc_read(ALC_REG_0103)
            self.alc_write(ALC_REG_0103, a | 0x30)
            p = self._path()
            change(p)
            self.path_write(bytes(p))
            return bytes(p)
        finally:
            m = self.ess_read(ESS_REG_MUTE)
            self.ess_write(ESS_REG_MUTE, m & ~0x03 & 0xFF)

    def set_rear_jack(self, mode: str) -> bytes:
        """c02: ESS mute, ALC 0x0103 |= 0x30, path byte0, ESS unmute (10 transfers).

        Returns the path bytes written."""
        if mode not in REAR_JACK:
            raise ValueError(f"unknown rear jack mode {mode!r}: use headphone or lineout")

        def change(p: bytearray) -> None:
            p[0] = REAR_JACK[mode]
        return self._muted_path_change(change)

    def _set_input_byte(self, i: int, value: int) -> bytes:
        """Read-modify-write of path byte ``i`` (1 or 2) alone: one read, one write."""
        p = self._path()
        p[i] = value
        if bytes(p[1:]) not in PATH_INPUTS_SEEN:
            raise ValueError(
                f"that would make path bytes 1-2 = {p[1:].hex(' ')} (input 3 = Line-In with the mic "
                "jack at mic level), which no capture shows: refused. Use 'input-preset line-in', "
                "or set 'mic-jack line' before 'input-source line' / 'input-source spdif' before "
                "'mic-jack mic'.")
        self.path_write(bytes(p))
        return bytes(p)

    def set_input_source(self, source: str) -> bytes:
        """Path byte1 only: what input interface 3 records (S/PDIF in or Line-In).

        Nexus never sends this byte alone, so no follow-ups are sent (see set_input_preset).
        Returns the path bytes written."""
        if source not in INPUT_SOURCE:
            raise ValueError(f"unknown input source {source!r}: use spdif or line")
        return self._set_input_byte(1, INPUT_SOURCE[source])

    def set_mic_jack(self, mode: str) -> bytes:
        """Path byte2 only: the rear mic jack at mic or line level. No follow-ups.

        Returns the path bytes written."""
        if mode not in MIC_JACK:
            raise ValueError(f"unknown mic jack mode {mode!r}: use mic or line")
        return self._set_input_byte(2, MIC_JACK[mode])

    def set_input_preset(self, preset: str) -> bytes:
        """c03: Nexus' Microphone / Line-In switch = path bytes 1-2 together, then
        Windows' UAC2 follow-ups. Returns the path bytes written."""
        if preset not in INPUT_PRESET:
            raise ValueError(f"unknown input preset {preset!r}: use mic or line-in")
        p = self._path()
        p[1:] = INPUT_PRESET[preset]
        self.path_write(bytes(p))
        if preset == "line-in":
            # Windows unmutes FU 0x1c (FU28) ch1+ch2 here. FU28 is input interface 3's unit,
            # used for Line-In and S/PDIF In alike (c22, c26). The descriptor puts it after
            # IT12 (S/PDIF in) with a master mute only, so the per-channel writes are outside
            # the descriptor. Replicated as captured, named by unit number.
            hint = "amixer -c AEX sset 'IEC958 In' cap   (FU28 master switch; unverified equivalent)"
            for ch in (1, 2):
                self._class(self.fu_mute, FU_INPUT3, ch, 0, hint=hint)
            return bytes(p)
        # Back to Microphone: Windows sends the path write twice (second time read-modify-write
        # again), then twice re-asserts the rear mic FU 0x1a (FU26) at its Windows level
        # (0 dB, unmuted) and ALC regs 0x1700 / 0x0322 with their current values.
        # c04 and c20 show the same round at a capture stream start, so it is the driver's
        # mic-path setup rather than part of the jack change itself.
        p = self._path()
        p[1:] = INPUT_PRESET[preset]
        self.path_write(bytes(p))
        hint = "amixer -c AEX sset Mic,0 0dB cap   (FU26 = rear mic; index assumed)"
        for _ in range(2):
            self._class(self.fu_volume, FU_MIC_REAR, 1, 0, hint=hint)
            self.alc_write(ALC_REG_1700, self.alc_read(ALC_REG_1700))
            self.alc_write(ALC_REG_0322, self.alc_read(ALC_REG_0322))
            self._class(self.fu_volume, FU_MIC_REAR, 2, 0, hint=hint)
            self._class(self.fu_mute, FU_MIC_REAR, 1, 0, hint=hint)
            self._class(self.fu_mute, FU_MIC_REAR, 2, 0, hint=hint)
            self._class(self.fu_volume, FU_MIC_REAR, 1, 0, hint=hint)
            self._class(self.fu_volume, FU_MIC_REAR, 2, 0, hint=hint)
        return bytes(p)

    # ---- Headphone Gain / rear volume ----

    def set_hp_gain(self, gain: str, base_db: float, check_jack: bool = True) -> int:
        """c02: SET_CUR Volume FU 0x1e ch1 then ch2, no vendor command. Returns the raw value."""
        raw = hp_gain_raw(gain, base_db)
        if check_jack and self.get_rear_jack() != "headphone":
            self.warnings.append("rear jack is set to Line-Out: Headphone Gain is a headphone setting "
                                 "(Windows hides it in Line-Out mode); this only lowers the RCA level. "
                                 "In Line-Out mode Windows sends the volume unchanged (see rear-volume).")
        hint = f"amixer -c AEX sset Speaker {raw / 256:.2f}dB   (FU30; needs kernel 7.3.4 or the 0001 patch)"
        for ch in (1, 2):
            self._class(self.fu_volume, FU_REAR_OUT, ch, raw, hint=hint)
        return raw

    def set_lineout_volume(self, db: float, check_jack: bool = True) -> int:
        """c21: SET_CUR Volume FU 0x1e ch1 then ch2 = dB x 256 (Line-Out mode, no curve)."""
        raw = lineout_volume_raw(db)
        if check_jack and self.get_rear_jack() != "lineout":
            self.warnings.append("rear jack is set to Headphone: there Windows applies the Headphone "
                                 "Gain curve (use hp-gain); this sends the Line-Out value unchanged.")
        hint = f"amixer -c AEX sset Speaker {raw / 256:.1f}dB   (FU30; needs kernel 7.3.4 or the 0001 patch)"
        for ch in (1, 2):
            self._class(self.fu_volume, FU_REAR_OUT, ch, raw, hint=hint)
        return raw

    # ---- DSD mode (experimental) ----

    def set_dsd_mode(self, output: str, mode: str) -> bytes:
        """One 40 6C wIndex 0 write; other bytes 0xff (leave alone). No read exists.

        pcm is what Windows sends at every PCM (and DoP) stream open. 1-3 = native DSD,
        the only candidate DSD path (the card did not decode DoP in the c08 loop test)."""
        m = check_dsd_mode(output, mode)
        data = bytearray(b"\xff\xff\xff\xff")
        data[DSD_OUTPUT_BYTE[output]] = m
        self.t.ctrl_out(RT_VENDOR_OUT, REQ_FW_WRITE, 0, FW_DSD_MODE, bytes(data))
        return bytes(data)

    # ---- save / restore ----

    def read_state(self, dsd: dict | None = None) -> CardState:
        """The card's path bytes and filter. DSD mode has no read: pass the recorded intent."""
        p = self._path()
        f = self.ess_read(ESS_REG_FILTER) & FILTER_MASK
        return CardState(path=bytes(p), filter=f, dsd=dict(dsd or {}))

    def apply_state(self, s: CardState) -> None:
        """Re-apply a saved state, each part only if saved.

        1. Filter: read-modify-write of reg 0x58 bits[2:0].
        2. Path: all 3 bytes in one write, inside the rear jack's mute wrapper (ESS 0x56 |= 3,
           ALC 0x0103 |= 0x30, path, ESS 0x56 &= ~3), as Windows' resume ends (c14). The
           card comes back from S3 with 0x56 = 03, so the wrapper's unmute is needed too.
        3. DSD: PCM only. Every output with a recorded DSD intent gets `pcm` (one 6C wIndex 0
           write each), whatever mode was recorded: a native DSD mode left on after a resume
           turns all PCM into noise (and Windows replays stored modes, the stale-DSD risk).
           Native DSD is the player's job, set per stream with `dsd-mode`.
        """
        check_state(s)
        if s.filter is not None:
            self.set_filter(s.filter)
        if s.path is not None:
            def change(p: bytearray) -> None:
                p[:] = bytes(s.path)
            self._muted_path_change(change)
        for output in DSD_OUTPUT_BYTE:
            if output in s.dsd:
                self.set_dsd_mode(output, "pcm")

    # ---- status ----

    def status(self) -> dict:
        f = self.get_filter()
        mute = self.ess_read(ESS_REG_MUTE)
        path = self.get_path()
        return {
            "filter": f,
            "dac_mute_bits": mute & 0x03,
            "path": path,
            "rear_jack": path.rear_jack,
            "input_source": path.input_source,
            "mic_jack": path.mic_jack,
            "input_preset": path.preset,
            # No read request for 6C wIndex 0 appears in any capture: not sent.
            "dsd_mode": None,
        }
