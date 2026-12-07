#!/usr/bin/env python3
"""Rebuild tests/captures/ from the TestRig captures: control transfers only.

Usage: python3 tools/trim_captures.py CAPTURES_DIR
"""
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
from aexctl.pcap import trim  # noqa: E402

NAMES = ["c01-filter", "c02-hpgain", "c03-micjack", "c04-dsdtest", "c05-dsd-native",
         "c14-sleep", "c21-volsweep"]

if len(sys.argv) != 2:
    sys.exit("usage: python3 tools/trim_captures.py CAPTURES_DIR")
src = sys.argv[1]
dst = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "tests", "captures")
for n in NAMES:
    k = trim(os.path.join(src, n + ".pcapng"), os.path.join(dst, n + ".ctl.pcapng"))
    print(f"{n}: {k} control packets")
