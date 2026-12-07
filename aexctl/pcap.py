"""Minimal reader for USBPcap pcapng captures (Windows, linktype 249).

Pairs each setup with its completion so an IN transfer carries its reply. Only control transfers are returned.
"""

from __future__ import annotations

import struct
from dataclasses import dataclass

from .transport import Transfer

USBPCAP_CONTROL = 2


@dataclass
class CapturedTransfer:
    time: float          # seconds since the first packet of the capture
    transfer: Transfer
    status: int = 0      # USBD status of the completion (0 = success)


def _packets(path):
    with open(path, "rb") as f:
        d = f.read()
    i = 0
    while i + 12 <= len(d):
        bt, bl = struct.unpack_from("<II", d, i)
        if bl < 12:
            raise ValueError(f"{path}: bad pcapng block length at {i}")
        if bt == 6:  # Enhanced Packet Block, microsecond timestamps (USBPcap default)
            _, tsh, tsl, cap, _ln = struct.unpack_from("<IIIII", d, i + 8)
            yield ((tsh << 32) | tsl) / 1e6, d[i + 28:i + 28 + cap], d[i:i + bl]
        i += bl


def read_control_transfers(path) -> list[CapturedTransfer]:
    out: list[CapturedTransfer] = []
    pending: dict[int, CapturedTransfer] = {}
    t0 = None
    for ts, p, _blk in _packets(path):
        if t0 is None:
            t0 = ts
        hl, irp, st, _fn, info, _bus, _dev, _ep, tt, _dl = struct.unpack_from("<HQIHBHHBBI", p, 0)
        if tt != USBPCAP_CONTROL or hl < 28:
            continue
        stage = p[27]
        body = p[hl:]
        completion = bool(info & 1)
        if stage == 0 and not completion and len(body) >= 8:
            bm, br, wv, wi, wl = struct.unpack_from("<BBHHH", body, 0)
            data = bytes(body[8:]) if not (bm & 0x80) else b""
            ct = CapturedTransfer(ts - t0, Transfer(bm, br, wv, wi, wl, data))
            out.append(ct)
            pending[irp] = ct
        elif completion and irp in pending:
            ct = pending.pop(irp)
            ct.status = st
            if ct.transfer.is_in and body and stage in (1, 3):
                t = ct.transfer
                ct.transfer = Transfer(t.bmRequestType, t.bRequest, t.wValue, t.wIndex, t.wLength, bytes(body))
    return out


def window(transfers, start: float, end: float, card_only: bool = True) -> list[Transfer]:
    """Transfers whose setup time is in [start, end). card_only drops standard requests."""
    res = []
    for ct in transfers:
        if start <= ct.time < end:
            if card_only and (ct.transfer.bmRequestType & 0x60) == 0:
                continue
            res.append(ct.transfer)
    return res


def trim(src, dst) -> int:
    """Write a copy of ``src`` holding only control-transfer packets.

    The new file gets a fresh section header with no options (no host or OS
    strings) and a minimal interface block (linktype 249, microsecond timestamps).
    Returns the number of packets kept.
    """
    shb_body = struct.pack("<IHHq", 0x1A2B3C4D, 1, 0, -1)
    shb = struct.pack("<II", 0x0A0D0D0A, 12 + len(shb_body)) + shb_body + struct.pack("<I", 12 + len(shb_body))
    opts = struct.pack("<HH", 9, 1) + b"\x06\x00\x00\x00" + struct.pack("<HH", 0, 0)   # if_tsresol = 6
    idb_body = struct.pack("<HHI", 249, 0, 0xFFFF) + opts
    idb = struct.pack("<II", 1, 12 + len(idb_body)) + idb_body + struct.pack("<I", 12 + len(idb_body))
    kept = 0
    with open(dst, "wb") as f:
        f.write(shb + idb)
        for _ts, p, blk in _packets(src):
            if len(p) >= 27 and struct.unpack_from("<HQIHBHHBBI", p, 0)[8] == USBPCAP_CONTROL:
                f.write(blk)
                kept += 1
    return kept
