"""MockTransport: an in-memory AE-X that answers the captured requests.

Defaults are the power-on/idle values seen in the Windows captures
(ES9039 0x58 = b8, 0x56 = 00; ALC 0x0103 = c3, 0x1700 = fd, 0x0322 = 3f;
path = 00 00 00 = rear jack Line-Out, input 3 = S/PDIF in, mic jack at mic level).
After S3 the real card reads path 00 00 00 and ESS 0x56 = 03 (c14): pass those to
model a resumed card.
"""

from __future__ import annotations

from .transport import (
    CS_MUTE, CS_VOLUME, FW_DSD_MODE, FW_PATH, REQ_ALC_READ, REQ_ALC_WRITE, REQ_FW_READ,
    REQ_FW_WRITE, REQ_I2C_SELECT, REQ_I2C_WRITE, RT_CLASS_OUT, RT_VENDOR_IN, RT_VENDOR_OUT,
    ClassRequestUnavailable, Transport,
)


class MockTransport(Transport):
    def __init__(self, ess=None, alc=None, path=b"\x00\x00\x00", dsd_mode=b"\x00\x00\x00\xff",
                 class_busy: bool = False) -> None:
        super().__init__()
        self.ess = {0x56: 0x00, 0x58: 0xB8}
        self.ess.update(ess or {})
        self.alc = {0x0103: 0xC3, 0x1700: 0xFD, 0x0322: 0x3F}
        self.alc.update(alc or {})
        self.path = bytearray(path)
        # Write-only on the card; kept here so tests can check what was set.
        self.dsd_mode = bytearray(dsd_mode)
        self.fu: dict[tuple[int, int, int], int] = {}   # (unit, control selector, channel) -> value
        self.ess_ptr: int | None = None
        # Simulates snd-usb-audio owning interface 0 (what a real Linux PC does).
        self.class_busy = class_busy

    def _in(self, bm, req, wv, wi, length):
        if bm == RT_VENDOR_IN and req == REQ_I2C_SELECT:
            if self.ess_ptr is None:
                raise AssertionError("ESS read without a 40 3D register select first")
            return bytes([self.ess[self.ess_ptr]])   # 1 byte although wLength is 2 (as on the card)
        if bm == RT_VENDOR_IN and req == REQ_ALC_READ:
            return bytes([self.alc[wi]])
        if bm == RT_VENDOR_IN and req == REQ_FW_READ and wi == FW_PATH:
            return bytes(self.path)
        raise AssertionError(f"mock: unhandled IN {bm:02x} {req:02x}")

    def _out(self, bm, req, wv, wi, data):
        if bm == RT_VENDOR_OUT and req == REQ_I2C_SELECT:
            self.ess_ptr = data[0]
        elif bm == RT_VENDOR_OUT and req == REQ_I2C_WRITE:
            self.ess[data[0]] = data[1]
        elif bm == RT_VENDOR_OUT and req == REQ_ALC_WRITE:
            self.alc[wi] = data[0]
        elif bm == RT_VENDOR_OUT and req == REQ_FW_WRITE and wi == FW_PATH:
            self.path[:] = data
        elif bm == RT_VENDOR_OUT and req == REQ_FW_WRITE and wi == FW_DSD_MODE:
            for i, b in enumerate(data):
                if b != 0xFF:          # 0xff = leave that interface alone
                    self.dsd_mode[i] = b
        elif bm == RT_CLASS_OUT:
            if self.class_busy:
                raise ClassRequestUnavailable("mock: snd-usb-audio owns interface 0 (EBUSY)")
            cs, ch, unit = wv >> 8, wv & 0xFF, wi >> 8
            if cs == CS_VOLUME:
                self.fu[(unit, cs, ch)] = int.from_bytes(data, "little", signed=True)
            elif cs == CS_MUTE:
                self.fu[(unit, cs, ch)] = data[0]
        else:
            raise AssertionError(f"mock: unhandled OUT {bm:02x} {req:02x}")
