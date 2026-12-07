"""Transports: how control transfers reach the card (or don't).

Every transfer goes through ``Transport.ctrl_in`` / ``Transport.ctrl_out``.
Before anything is sent, ``check_request`` compares it against the list of
requests seen in Windows captures; anything else is refused.
"""

from __future__ import annotations

import errno
from dataclasses import dataclass

from . import PRODUCT_ID, VENDOR_ID

# --- request constants (all from the TestRig captures of the Windows driver) ---

# Vendor requests, EP0, device recipient.
RT_VENDOR_OUT = 0x40
RT_VENDOR_IN = 0xC0
REQ_I2C_SELECT = 0x3D   # OUT: [reg, 00] selects the register; IN: reads it (1 byte back)
REQ_I2C_WRITE = 0x3E    # OUT: [reg, value]
REQ_ALC_WRITE = 0x24    # OUT wIndex = ALC register, 1 byte
REQ_ALC_READ = 0x25     # IN  wIndex = ALC register, 1 byte
REQ_FW_WRITE = 0x6C     # OUT firmware command, wIndex selects which
REQ_FW_READ = 0x6D      # IN  firmware command read-back

ESS_I2C_ADDR = 0x0048   # wValue: ES9039Q2M on I2C address 0x48
ESS_WINDEX = 0x0100

ESS_REG_MUTE = 0x56     # bits[1:0] set during a rear jack change
ESS_REG_FILTER = 0x58   # bits[2:0] = digital filter

ALC_REG_0103 = 0x0103   # |= 0x30 during a rear jack change
ALC_REG_1700 = 0x1700   # re-asserted after Nexus' input switch goes back to Microphone
ALC_REG_0322 = 0x0322   # same

FW_PATH = 0x0006        # 3 bytes: [rear jack, input 3 source, mic jack mode] (see controls.py)
FW_DSD_MODE = 0x0000    # 4 bytes, write only: per-interface DSD mode

# Path bytes 1-2 seen on the wire (c03, c14, c20, c26b): 00 00 = Nexus "Microphone",
# 01 01 = Nexus "Line-In", 00 01 = what Windows' resume leaves (c14). 01 00 (input 3 =
# Line-In with the jack at mic level) is in no capture, so it is never sent.
PATH_INPUTS_SEEN = (b"\x00\x00", b"\x00\x01", b"\x01\x01")

# UAC2 class request, interface recipient (interface 0 = AudioControl).
RT_CLASS_OUT = 0x21
UAC2_CUR = 0x01
CS_MUTE = 0x01
CS_VOLUME = 0x02

FU_MIC_REAR = 0x1A      # FU26: IT10 (rear Mic/Line-In jack) -> capture iface 1
FU_INPUT3 = 0x1C        # FU28: input interface 3 (EP 0x84) = S/PDIF in or Line-In, by path byte1
FU_REAR_OUT = 0x1E      # FU30: rear HP / RCA (ES9039), playback iface 5

ALC_REGS = (ALC_REG_0103, ALC_REG_1700, ALC_REG_0322)
ESS_REGS = (ESS_REG_MUTE, ESS_REG_FILTER)
FU_UNITS = (FU_MIC_REAR, FU_INPUT3, FU_REAR_OUT)


class RefusedRequest(Exception):
    """A request that no Windows capture shows: never sent."""


class TransportError(Exception):
    """The transport could not complete a transfer."""


class ClassRequestUnavailable(TransportError):
    """A UAC2 class request could not be sent because snd-usb-audio owns interface 0."""


@dataclass(frozen=True)
class Transfer:
    """One control transfer. ``data`` is the OUT payload or the IN reply."""

    bmRequestType: int
    bRequest: int
    wValue: int
    wIndex: int
    wLength: int
    data: bytes = b""

    @property
    def is_in(self) -> bool:
        return bool(self.bmRequestType & 0x80)

    def __str__(self) -> str:
        head = (f"{self.bmRequestType:02x} {self.bRequest:02x} wValue {self.wValue:04x} "
                f"wIndex {self.wIndex:04x} len {self.wLength}")
        if self.is_in:
            return f"IN  {head} -> {self.data.hex(' ') if self.data else '(no data)'}"
        return f"OUT {head} [{self.data.hex(' ')}]"


def check_request(bm: int, req: int, wv: int, wi: int, length: int, data: bytes | None = None) -> None:
    """Raise RefusedRequest unless this exact request shape was seen from Windows."""
    out = data is not None
    ok = False
    if bm == RT_VENDOR_OUT and req == REQ_I2C_SELECT:
        ok = wv == ESS_I2C_ADDR and wi == ESS_WINDEX and length == 2 and out \
            and len(data) == 2 and data[0] in ESS_REGS and data[1] == 0
    elif bm == RT_VENDOR_IN and req == REQ_I2C_SELECT:
        ok = wv == ESS_I2C_ADDR and wi == ESS_WINDEX and length == 2 and not out
    elif bm == RT_VENDOR_OUT and req == REQ_I2C_WRITE:
        ok = wv == ESS_I2C_ADDR and wi == ESS_WINDEX and length == 2 and out \
            and len(data) == 2 and data[0] in ESS_REGS
    elif bm == RT_VENDOR_IN and req == REQ_ALC_READ:
        ok = wv == 0 and wi in ALC_REGS and length == 1 and not out
    elif bm == RT_VENDOR_OUT and req == REQ_ALC_WRITE:
        ok = wv == 0 and wi in ALC_REGS and length == 1 and out and len(data) == 1
    elif bm == RT_VENDOR_IN and req == REQ_FW_READ:
        ok = wv == 0 and wi == FW_PATH and length == 3 and not out
    elif bm == RT_VENDOR_OUT and req == REQ_FW_WRITE:
        if wv == 0 and wi == FW_PATH:
            ok = length == 3 and out and len(data) == 3 and data[0] in (0, 1) \
                and bytes(data[1:]) in PATH_INPUTS_SEEN
        elif wv == 0 and wi == FW_DSD_MODE:
            ok = length == 4 and out and len(data) == 4 and data[3] == 0xFF \
                and all(b in (0, 1, 2, 3, 0xFF) for b in data[:3]) and data[2] in (0, 0xFF)
    elif bm == RT_CLASS_OUT and req == UAC2_CUR:
        cs, ch = wv >> 8, wv & 0xFF
        unit, iface = wi >> 8, wi & 0xFF
        ok = iface == 0 and unit in FU_UNITS and ch in (1, 2) and out and len(data) == length \
            and ((cs == CS_MUTE and length == 1 and data[0] in (0, 1)) or (cs == CS_VOLUME and length == 2))
    # Everything else (including 40 58 / C0 59 wValue 0x38, which the AE-X STALLs, and
    # 40 6C wIndex 0 reads, which nobody has seen) is refused.
    if not ok:
        payload = "" if data is None else f" data {bytes(data).hex(' ')}"
        raise RefusedRequest(f"refusing undocumented request {bm:02x} {req:02x} wValue {wv:04x} "
                             f"wIndex {wi:04x} len {length}{payload}")


class Transport:
    """Base class: validates and records every transfer; subclasses do the I/O."""

    def __init__(self) -> None:
        self.log: list[Transfer] = []

    def ctrl_in(self, bmRequestType: int, bRequest: int, wValue: int, wIndex: int, length: int) -> bytes:
        check_request(bmRequestType, bRequest, wValue, wIndex, length)
        reply = bytes(self._in(bmRequestType, bRequest, wValue, wIndex, length))
        self.log.append(Transfer(bmRequestType, bRequest, wValue, wIndex, length, reply))
        return reply

    def ctrl_out(self, bmRequestType: int, bRequest: int, wValue: int, wIndex: int, data: bytes) -> None:
        data = bytes(data)
        check_request(bmRequestType, bRequest, wValue, wIndex, len(data), data)
        self._out(bmRequestType, bRequest, wValue, wIndex, data)
        self.log.append(Transfer(bmRequestType, bRequest, wValue, wIndex, len(data), data))

    def _in(self, bm, req, wv, wi, length) -> bytes:  # pragma: no cover - abstract
        raise NotImplementedError

    def _out(self, bm, req, wv, wi, data) -> None:  # pragma: no cover - abstract
        raise NotImplementedError

    def close(self) -> None:
        pass


def is_read_step(bm: int, req: int) -> bool:
    """True for the transfers of a documented read procedure.

    40 3D is technically an OUT (it points the ESS register pointer), but it changes
    no setting and is always followed by the C0 3D read, so it counts as a read step.
    """
    return bm == RT_VENDOR_IN or (bm == RT_VENDOR_OUT and req == REQ_I2C_SELECT)


class DryRunTransport(Transport):
    """Prints transfers instead of sending them.

    Reads are answered by ``model`` (normally a MockTransport holding the power-on
    state seen in the captures) so nothing reaches any device. With ``live`` set,
    read steps go to ``live`` (the real card) and only writes are suppressed.
    """

    def __init__(self, model: Transport, live: Transport | None = None, printer=print) -> None:
        super().__init__()
        self.model = model
        self.live = live
        self.printer = printer

    def _in(self, bm, req, wv, wi, length):
        if self.live is not None:
            reply = self.live.ctrl_in(bm, req, wv, wi, length)
            self.printer(f"[dry-run] read  (live)    IN  {bm:02x} {req:02x} {wv:04x} {wi:04x} -> {reply.hex(' ')}")
        else:
            reply = self.model.ctrl_in(bm, req, wv, wi, length)
            self.printer(f"[dry-run] read  (assumed) IN  {bm:02x} {req:02x} {wv:04x} {wi:04x} -> {reply.hex(' ')}")
        return reply

    def _out(self, bm, req, wv, wi, data):
        if is_read_step(bm, req):
            if self.live is not None:
                self.live.ctrl_out(bm, req, wv, wi, data)
            else:
                self.model.ctrl_out(bm, req, wv, wi, data)
            self.printer(f"[dry-run] read  select    OUT {bm:02x} {req:02x} {wv:04x} {wi:04x} [{data.hex(' ')}]")
            return
        # Keep the model in step so later reads in the same run see the write.
        self.model.ctrl_out(bm, req, wv, wi, data)
        self.printer(f"[dry-run] WOULD SEND      OUT {bm:02x} {req:02x} {wv:04x} {wi:04x} [{data.hex(' ')}]")


UDEV_HINT = ("No permission to open the AE-X (041e:32b6). 'sudo ./install.sh' installs the udev rule\n"
             "(udev/70-aex.rules) that gives the logged-in desktop user access; or run with sudo.")


class PyUsbTransport(Transport):
    """The real card, through pyusb/libusb, EP0 only.

    Does not detach snd-usb-audio, set a configuration or claim interfaces. Vendor
    requests (device recipient) work alongside snd-usb-audio. UAC2 class requests
    (interface recipient) need interface 0, which snd-usb-audio owns, so the kernel
    refuses them with EBUSY; they raise ClassRequestUnavailable (use ALSA instead).
    """

    TIMEOUT_MS = 1000

    def __init__(self) -> None:
        super().__init__()
        try:
            import usb.core  # noqa: F401
        except ImportError as e:  # pragma: no cover - depends on the system
            raise TransportError("pyusb is not installed: pip install pyusb") from e
        import usb.core
        self._usb = usb
        self.dev = usb.core.find(idVendor=VENDOR_ID, idProduct=PRODUCT_ID)
        if self.dev is None:
            raise TransportError("Sound Blaster AE-X (041e:32b6) not found on USB")

    def _wrap(self, fn, bm):
        try:
            return fn()
        except self._usb.core.USBError as e:
            if e.errno in (errno.EACCES, errno.EPERM):
                raise TransportError(UDEV_HINT) from e
            if e.errno == errno.EBUSY and bm == RT_CLASS_OUT:
                raise ClassRequestUnavailable(
                    "UAC2 class request refused (EBUSY): snd-usb-audio owns interface 0. "
                    "Use the ALSA mixer for this instead.") from e
            raise TransportError(f"USB transfer failed: {e}") from e

    def _in(self, bm, req, wv, wi, length):
        return bytes(self._wrap(lambda: self.dev.ctrl_transfer(bm, req, wv, wi, length, self.TIMEOUT_MS), bm))

    def _out(self, bm, req, wv, wi, data):
        n = self._wrap(lambda: self.dev.ctrl_transfer(bm, req, wv, wi, data, self.TIMEOUT_MS), bm)
        if n != len(data):
            raise TransportError(f"short OUT transfer: {n} of {len(data)} bytes")

    def close(self) -> None:
        self._usb.util.dispose_resources(self.dev)

