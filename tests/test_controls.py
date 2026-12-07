"""Round trips, the gain curve, refusals, save/restore, dry-run and the snd-usb-audio (EBUSY) path."""

import json
import os
import shutil
import tempfile
import unittest
from unittest import mock as um

from aexctl import cli, state, transport
from aexctl.controls import (
    AEX, FILTERS, CardState, hp_gain_raw, lineout_volume_raw, parse_filter, path_seen,
)
from aexctl.mock import MockTransport
from aexctl.transport import (
    FW_PATH, PATH_INPUTS_SEEN, RefusedRequest, TransportError, check_request, is_read_step,
)

# Every path state the captures show (c02, c03, c14), and the one they never show.
SEEN_PATHS = [bytes([b0]) + b12 for b0 in (0, 1) for b12 in PATH_INPUTS_SEEN]
UNSEEN_INPUTS = b"\x01\x00"

_saved_env = {}


def setUpModule():
    """Keep every test away from the user's real ~/.local/state."""
    _saved_env["dir"] = tempfile.mkdtemp(prefix="aex-ctl-test-")
    _saved_env["old"] = os.environ.get("XDG_STATE_HOME")
    os.environ["XDG_STATE_HOME"] = _saved_env["dir"]


def tearDownModule():
    if _saved_env["old"] is None:
        os.environ.pop("XDG_STATE_HOME", None)
    else:
        os.environ["XDG_STATE_HOME"] = _saved_env["old"]
    shutil.rmtree(_saved_env["dir"], ignore_errors=True)


def path_writes(mock):
    return [t.data for t in mock.log if (t.bmRequestType, t.bRequest, t.wIndex) == (0x40, 0x6C, FW_PATH)]


class TestRoundTrips(unittest.TestCase):
    def test_filter_all_values_keep_upper_bits(self):
        mock = MockTransport(ess={0x58: 0xB8})
        card = AEX(mock)
        for f in FILTERS:
            card.set_filter(f.value)
            self.assertEqual(card.get_filter(), f)
            self.assertEqual(mock.ess[0x58] & 0xF8, 0xB8)

    def test_filter_names(self):
        self.assertEqual(parse_filter("lin-fast").value, 2)
        self.assertEqual(parse_filter("Minimum Phase").value, 0)
        self.assertEqual(parse_filter("7").value, 7)
        for bad in ("8", "-1", "fast", ""):
            with self.assertRaises(ValueError):
                parse_filter(bad)

    def test_rear_jack(self):
        card = AEX(MockTransport())
        for m in ("headphone", "lineout", "headphone"):
            card.set_rear_jack(m)
            self.assertEqual(card.get_rear_jack(), m)

    def test_mic_jack(self):
        mock = MockTransport()
        card = AEX(mock)
        for m, want in (("line", b"\x00\x00\x01"), ("mic", b"\x00\x00\x00"), ("line", b"\x00\x00\x01")):
            self.assertEqual(card.set_mic_jack(m), want)
            self.assertEqual(card.get_mic_jack(), m)
            self.assertEqual(bytes(mock.path), want)

    def test_input_source(self):
        mock = MockTransport(path=b"\x00\x00\x01")
        card = AEX(mock)
        for src, want in (("line", b"\x00\x01\x01"), ("spdif", b"\x00\x00\x01"), ("line", b"\x00\x01\x01")):
            self.assertEqual(card.set_input_source(src), want)
            self.assertEqual(card.get_input_source(), src)
            self.assertEqual(bytes(mock.path), want)

    def test_input_preset(self):
        mock = MockTransport()
        card = AEX(mock)
        for preset, want in (("line-in", b"\x00\x01\x01"), ("mic", b"\x00\x00\x00"), ("line-in", b"\x00\x01\x01")):
            self.assertEqual(card.set_input_preset(preset), want)
            self.assertEqual(card.get_input_preset(), preset)
            self.assertEqual(bytes(mock.path), want)

    def test_presets_write_exactly_what_nexus_sends(self):
        """c03: Line-In = one path write 01 01; Microphone = two path writes 00 00."""
        for start in SEEN_PATHS:
            for preset, b12, writes in (("line-in", b"\x01\x01", 1), ("mic", b"\x00\x00", 2)):
                mock = MockTransport(path=start)
                AEX(mock).set_input_preset(preset)
                self.assertEqual(path_writes(mock), [start[:1] + b12] * writes, (start.hex(), preset))

    def test_jacks_do_not_disturb_each_other(self):
        mock = MockTransport()
        card = AEX(mock)
        card.set_rear_jack("headphone")
        card.set_input_preset("line-in")
        self.assertEqual(bytes(mock.path), b"\x01\x01\x01")
        card.set_rear_jack("lineout")
        self.assertEqual(bytes(mock.path), b"\x00\x01\x01")
        card.set_input_source("spdif")
        self.assertEqual(bytes(mock.path), b"\x00\x00\x01")
        card.set_rear_jack("headphone")
        self.assertEqual(bytes(mock.path), b"\x01\x00\x01")
        card.set_mic_jack("mic")
        self.assertEqual(bytes(mock.path), b"\x01\x00\x00")
        card.set_input_preset("mic")
        self.assertEqual(bytes(mock.path), b"\x01\x00\x00")

    def test_only_the_intended_byte_changes(self):
        """From every captured path state, each single-byte command reads once, writes once,
        and the write differs from the read in its own byte only (or is refused unsent)."""
        cases = [("rear", 0, {"lineout": 0, "headphone": 1}),
                 ("source", 1, {"spdif": 0, "line": 1}),
                 ("mic", 2, {"mic": 0, "line": 1})]
        for start in SEEN_PATHS:
            for what, i, values in cases:
                for name, v in values.items():
                    mock = MockTransport(path=start)
                    card = AEX(mock)
                    fn = {"rear": card.set_rear_jack, "source": card.set_input_source,
                          "mic": card.set_mic_jack}[what]
                    want = bytearray(start)
                    want[i] = v
                    tag = (start.hex(" "), what, name)
                    if bytes(want[1:]) == UNSEEN_INPUTS:
                        with self.assertRaises(ValueError, msg=tag):
                            fn(name)
                        self.assertEqual(path_writes(mock), [], tag)
                        self.assertEqual(bytes(mock.path), start, tag)
                        continue
                    self.assertEqual(fn(name), bytes(want), tag)
                    self.assertEqual(path_writes(mock), [bytes(want)], tag)
                    self.assertEqual(bytes(mock.path), bytes(want), tag)
                    for j in range(3):
                        if j != i:
                            self.assertEqual(mock.path[j], start[j], tag)

    def test_single_byte_commands_send_only_the_path(self):
        """input-source / mic-jack: path read + path write, no FU or ALC follow-ups."""
        for fn, arg, start in ((AEX.set_input_source, "line", b"\x00\x00\x01"),
                               (AEX.set_input_source, "spdif", b"\x01\x01\x01"),
                               (AEX.set_mic_jack, "line", b"\x00\x00\x00"),
                               (AEX.set_mic_jack, "mic", b"\x00\x00\x01")):
            mock = MockTransport(path=start)
            fn(AEX(mock), arg)
            self.assertEqual([(t.bmRequestType, t.bRequest, t.wIndex) for t in mock.log],
                             [(0xC0, 0x6D, FW_PATH), (0x40, 0x6C, FW_PATH)], (fn.__name__, arg))

    def test_never_writes_line_source_with_mic_level_jack(self):
        """Bytes 1-2 = 01 00 is in no capture: both ways into it are refused before writing."""
        for fn, arg, start in ((AEX.set_input_source, "line", b"\x00\x00\x00"),
                               (AEX.set_input_source, "line", b"\x01\x00\x00"),
                               (AEX.set_mic_jack, "mic", b"\x00\x01\x01"),
                               (AEX.set_mic_jack, "mic", b"\x01\x01\x01")):
            mock = MockTransport(path=start)
            with self.assertRaises(ValueError) as cm:
                fn(AEX(mock), arg)
            self.assertIn("input-preset", str(cm.exception))
            self.assertEqual(path_writes(mock), [])
            self.assertEqual(bytes(mock.path), start)

    def test_reads_the_post_resume_state(self):
        """00 00 01 (c14, c26b): S/PDIF on input 3, mic jack at line level, no Nexus preset."""
        card = AEX(MockTransport(path=b"\x00\x00\x01"))
        p = card.get_path()
        self.assertEqual((p.rear_jack, p.input_source, p.mic_jack, p.preset), ("lineout", "spdif", "line", None))

    def test_unseen_path_read_is_refused(self):
        for start in (b"\x00\x01\x00", b"\x02\x00\x00", b"\x00\x00\x02"):
            for fn, arg in ((AEX.set_input_source, "spdif"), (AEX.set_mic_jack, "line"),
                            (AEX.set_input_preset, "mic"), (AEX.set_rear_jack, "lineout")):
                mock = MockTransport(path=start)
                with self.assertRaises(TransportError):
                    fn(AEX(mock), arg)
                self.assertEqual(path_writes(mock), [], (start.hex(), fn.__name__))
                self.assertEqual(mock.ess[0x56], 0)   # rear jack: the unmute still ran

    def test_rear_jack_mute_is_cleared(self):
        mock = MockTransport()
        AEX(mock).set_rear_jack("headphone")
        self.assertEqual(mock.ess[0x56], 0)
        self.assertEqual(mock.alc[0x0103], 0xF3)

    def test_rear_jack_unmutes_even_if_path_is_odd(self):
        mock = MockTransport(path=b"\x02\x00\x00")   # never seen: must refuse, not write
        with self.assertRaises(TransportError):
            AEX(mock).set_rear_jack("headphone")
        self.assertEqual(mock.ess[0x56], 0)
        self.assertEqual(bytes(mock.path), b"\x02\x00\x00")

    def test_hp_gain_sets_both_channels(self):
        mock = MockTransport(path=b"\x01\x00\x00")
        card = AEX(mock)
        raw = card.set_hp_gain("low", -24)
        self.assertEqual(mock.fu[(0x1E, 2, 1)], raw)
        self.assertEqual(mock.fu[(0x1E, 2, 2)], raw)
        self.assertEqual(card.warnings, [])

    def test_hp_gain_warns_on_lineout(self):
        card = AEX(MockTransport(path=b"\x00\x00\x00"))
        card.set_hp_gain("low", -24)
        self.assertEqual(len(card.warnings), 1)
        self.assertIn("Line-Out", card.warnings[0])

    def test_dsd_mode_state(self):
        mock = MockTransport()
        card = AEX(mock)
        card.set_dsd_mode("rear", "dsd64")
        self.assertEqual(bytes(mock.dsd_mode), b"\x00\x01\x00\xff")
        card.set_dsd_mode("front", "dsd128")
        self.assertEqual(bytes(mock.dsd_mode), b"\x02\x01\x00\xff")
        card.set_dsd_mode("rear", "pcm")
        card.set_dsd_mode("front", "pcm")
        self.assertEqual(bytes(mock.dsd_mode), b"\x00\x00\x00\xff")

    def test_status(self):
        s = AEX(MockTransport(ess={0x58: 0xBA}, path=b"\x01\x01\x01")).status()
        self.assertEqual(s["filter"].value, 2)
        self.assertEqual((s["rear_jack"], s["input_source"], s["mic_jack"], s["input_preset"]),
                         ("headphone", "line", "line", "line-in"))
        self.assertEqual(s["path"].raw, b"\x01\x01\x01")
        self.assertIsNone(s["dsd_mode"])


class TestLineOutVolume(unittest.TestCase):
    def test_identity(self):
        for db, raw in ((0, 0x0000), (-3, 0xFD00), (-1.5, 0xFE80), (-10.5, 0xF580), (-24, 0xE800),
                        (-127.5, 0x8080)):
            self.assertEqual(lineout_volume_raw(db) & 0xFFFF, raw, db)
            self.assertEqual(lineout_volume_raw(db), round(db * 256))

    def test_high_gain_is_the_lineout_mapping(self):
        """The headphone curves stay as they are; High = unchanged = Line-Out's identity."""
        for db in (0, -0.5, -24, -60, -100):
            self.assertEqual(hp_gain_raw("high", db), lineout_volume_raw(db))
        self.assertEqual(hp_gain_raw("low", -24) & 0xFFFF, 0xDEAB)

    def test_refusals(self):
        for bad in (0.5, -128, -127.75, -0.25, -24.1, float("nan")):
            with self.assertRaises(ValueError, msg=bad):
                lineout_volume_raw(bad)

    def test_sets_both_channels(self):
        mock = MockTransport()
        card = AEX(mock)
        self.assertEqual(card.set_lineout_volume(-10.5), -2688)
        self.assertEqual(mock.fu[(0x1E, 2, 1)], -2688)
        self.assertEqual(mock.fu[(0x1E, 2, 2)], -2688)
        self.assertEqual(card.warnings, [])

    def test_warns_in_headphone_mode(self):
        card = AEX(MockTransport(path=b"\x01\x00\x00"))
        card.set_lineout_volume(-24)
        self.assertEqual(len(card.warnings), 1)
        self.assertIn("hp-gain", card.warnings[0])


class TestSaveRestore(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp(prefix="aex-ctl-state-")
        self.file = os.path.join(self.dir, "sub", "state.json")

    def tearDown(self):
        shutil.rmtree(self.dir, ignore_errors=True)

    def test_default_path(self):
        self.assertEqual(state.default_state_path({"XDG_STATE_HOME": "/x/state"}, euid=1000),
                         "/x/state/aex-ctl/state.json")
        home = os.path.expanduser("~")
        for env in ({}, {"XDG_STATE_HOME": ""}, {"XDG_STATE_HOME": "relative/dir"}):
            self.assertEqual(state.default_state_path(env, euid=1000),
                             os.path.join(home, ".local", "state", "aex-ctl", "state.json"))

    def test_default_path_root_and_env(self):
        # root: the system file the boot/resume restore reads; AEX_CTL_STATE beats both
        self.assertEqual(state.default_state_path({"XDG_STATE_HOME": "/x"}, euid=0),
                         "/var/lib/aex-ctl/state.json")
        self.assertEqual(state.default_state_path({"AEX_CTL_STATE": "/e/s.json"}, euid=0), "/e/s.json")
        self.assertEqual(state.default_state_path({"AEX_CTL_STATE": "/e/s.json"}, euid=1000), "/e/s.json")

    def test_round_trip_over_s3(self):
        """Save from one card, restore onto a card that came back from S3 (path 00 00 00,
        ESS 0x56 = 03): path, filter and DSD intent return, the DAC ends unmuted."""
        before = MockTransport(ess={0x58: 0xBD}, path=b"\x01\x01\x01")
        saved = AEX(before).read_state({"rear": "pcm"})
        state.save(self.file, saved)
        loaded = state.load(self.file)
        self.assertEqual(loaded, saved)
        after = MockTransport(ess={0x56: 0x03, 0x58: 0xB8}, path=b"\x00\x00\x00",
                              dsd_mode=b"\x00\x00\x00\xff")
        AEX(after).apply_state(loaded)
        self.assertEqual(bytes(after.path), b"\x01\x01\x01")
        self.assertEqual(after.ess[0x58], 0xBD)
        self.assertEqual(after.ess[0x56], 0x00)
        self.assertEqual(after.alc[0x0103] & 0x30, 0x30)
        self.assertEqual([t.data for t in after.log if t.bRequest == 0x6C and t.wIndex == 0],
                         [b"\xff\x00\xff\xff"])

    def test_restore_fixes_the_windows_resume_bug(self):
        """c14: 00 01 01 before sleep, Windows leaves 00 00 01; restore brings 00 01 01 back."""
        mock = MockTransport(path=b"\x00\x00\x01")
        AEX(mock).apply_state(CardState(path=b"\x00\x01\x01"))
        self.assertEqual(bytes(mock.path), b"\x00\x01\x01")
        self.assertEqual(path_writes(mock), [b"\x00\x01\x01"])

    def test_restore_filter_keeps_upper_bits(self):
        mock = MockTransport(ess={0x58: 0xA8})
        AEX(mock).apply_state(CardState(filter=2))
        self.assertEqual(mock.ess[0x58], 0xAA)
        self.assertEqual(path_writes(mock), [])   # nothing else saved: nothing else sent

    def test_restore_sends_only_what_was_saved(self):
        mock = MockTransport()
        AEX(mock).apply_state(CardState(dsd={"rear": "dsd64", "front": "pcm"}))
        # PCM only: the recorded dsd64 comes back as pcm.
        self.assertEqual([t.data for t in mock.log], [b"\x00\xff\xff\xff", b"\xff\x00\xff\xff"])
        self.assertEqual(bytes(mock.dsd_mode), b"\x00\x00\x00\xff")

    def test_restore_order(self):
        """Filter RMW (3), then the mute wrapper around the path (10), then the DSD write."""
        mock = MockTransport()
        AEX(mock).apply_state(CardState(path=b"\x01\x00\x01", filter=7, dsd={"rear": "pcm"}))
        got = [(t.bRequest, t.wIndex, t.data[:1] if not t.is_in else b"") for t in mock.log]
        self.assertEqual(got, [
            (0x3D, 0x100, b"\x58"), (0x3D, 0x100, b""), (0x3E, 0x100, b"\x58"),
            (0x3D, 0x100, b"\x56"), (0x3D, 0x100, b""), (0x3E, 0x100, b"\x56"),
            (0x25, 0x103, b""), (0x24, 0x103, b"\xf3"),
            (0x6D, FW_PATH, b""), (0x6C, FW_PATH, b"\x01"),
            (0x3D, 0x100, b"\x56"), (0x3D, 0x100, b""), (0x3E, 0x100, b"\x56"),
            (0x6C, 0x0000, b"\xff"),
        ])

    def test_bad_state_files_are_refused(self):
        os.makedirs(os.path.dirname(self.file))
        for content in ('{"format": 1, "path": "00 01 00"}',     # 01 00 never seen
                        '{"format": 1, "path": "02 00 00"}',
                        '{"format": 1, "path": "00 00"}',
                        '{"format": 1, "path": "zz"}',
                        '{"format": 1, "filter": 8}',
                        '{"format": 1, "filter": true}',
                        '{"format": 1, "dsd": {"coax": "dsd64"}}',
                        '{"format": 1, "dsd": {"front": "dsd256"}}',
                        '{"format": 2}', '[]', 'not json'):
            with open(self.file, "w") as f:
                f.write(content)
            with self.assertRaises(state.StateFileError, msg=content):
                state.load(self.file)
        with self.assertRaises(ValueError):
            AEX(MockTransport()).apply_state(CardState(path=b"\x00\x01\x00"))

    def test_file_format(self):
        state.save(self.file, CardState(path=b"\x00\x00\x01", filter=3, dsd={"rear": "dsd64"}))
        with open(self.file) as f:
            self.assertEqual(json.load(f), {"format": 1, "path": "00 00 01", "filter": 3,
                                            "dsd": {"rear": "dsd64"}})

    def test_record_dsd_keeps_the_rest(self):
        state.save(self.file, CardState(path=b"\x01\x00\x00", filter=5))
        state.record_dsd(self.file, "rear", "dsd128")
        state.record_dsd(self.file, "front", "pcm")
        self.assertEqual(state.load(self.file),
                         CardState(path=b"\x01\x00\x00", filter=5, dsd={"rear": "dsd128", "front": "pcm"}))


class TestGainCurve(unittest.TestCase):
    def test_c02_values_at_minus_24(self):
        for gain, want in (("iem", 0xD6F4), ("low", 0xDEAB), ("high", 0xE800)):
            got = hp_gain_raw(gain, -24) & 0xFFFF
            self.assertLessEqual(abs(got - want), 1, f"{gain}: {got:#06x} vs {want:#06x}")

    def test_c02_values_exact(self):
        self.assertEqual(hp_gain_raw("iem", -24) & 0xFFFF, 0xD6F4)
        self.assertEqual(hp_gain_raw("low", -24) & 0xFFFF, 0xDEAB)

    def test_offsets_at_zero(self):
        self.assertEqual(hp_gain_raw("iem", 0), -21 * 256)
        self.assertEqual(hp_gain_raw("low", 0), round(-11.5 * 256))
        self.assertEqual(hp_gain_raw("mid", 0), -6 * 256)
        self.assertEqual(hp_gain_raw("high", 0), 0)

    def test_order_and_range(self):
        for b in (-60, -24, -6, 0):
            self.assertLess(hp_gain_raw("iem", b), hp_gain_raw("low", b))
            self.assertLess(hp_gain_raw("low", b), hp_gain_raw("mid", b))
            self.assertLess(hp_gain_raw("mid", b), hp_gain_raw("high", b))
        for bad in (0.5, 6, -101):
            with self.assertRaises(ValueError):
                hp_gain_raw("low", bad)
        with self.assertRaises(ValueError):
            hp_gain_raw("max", -10)


class TestRefusals(unittest.TestCase):
    def test_dsd_refusals_send_nothing(self):
        for out, mode in (("coax", "dsd64"), ("coax", "dsd256"), ("front", "dsd256"), ("rear", "dsd512"),
                          ("side", "pcm")):
            mock = MockTransport()
            with self.assertRaises(ValueError):
                AEX(mock).set_dsd_mode(out, mode)
            self.assertEqual(mock.log, [])

    def test_bad_modes_send_nothing(self):
        mock = MockTransport()
        card = AEX(mock)
        for fn, arg in ((card.set_rear_jack, "speaker"), (card.set_mic_jack, "spdif"),
                        (card.set_mic_jack, "linein"), (card.set_input_source, "mic"),
                        (card.set_input_preset, "line"), (card.set_filter, 8),
                        (card.set_lineout_volume, 1.0)):
            with self.assertRaises(ValueError):
                fn(arg)
        self.assertEqual(mock.log, [])

    def test_guard_refuses_undocumented(self):
        bad = [
            (0x40, 0x58, 0x0038, 0x0000, 4, b"\x00\x0f\x00\x00"),   # the AE-X STALLs it
            (0xC0, 0x59, 0x0038, 0x0000, 4, None),
            (0xC0, 0x6D, 0x0000, 0x0000, 4, None),                  # no 6C wIndex 0 read known
            (0x40, 0x3E, 0x0048, 0x0100, 2, b"\x10\x00"),           # other ESS register
            (0x40, 0x24, 0x0000, 0x0104, 1, b"\x00"),               # other ALC register
            (0x40, 0x6C, 0x0000, 0x0005, 1, b"\x00"),               # Audigy Fx Pro HP amp command
            (0x40, 0x6C, 0x0000, 0x0006, 3, b"\x02\x00\x00"),       # unseen path value
            (0x40, 0x6C, 0x0000, 0x0006, 3, b"\x00\x01\x00"),       # Line-In source, jack at mic level
            (0x40, 0x6C, 0x0000, 0x0006, 3, b"\x01\x01\x00"),
            (0x40, 0x6C, 0x0000, 0x0000, 4, b"\xff\xff\x01\xff"),   # DSD on coax
            (0x21, 0x01, 0x0201, 0x2900, 2, b"\x00\x00"),           # monitor FU, not used by the tool
            (0x00, 0x09, 0x0001, 0x0000, 0, b""),                   # SET_CONFIGURATION
        ]
        for bm, req, wv, wi, ln, data in bad:
            with self.assertRaises(RefusedRequest, msg=f"{bm:02x} {req:02x}"):
                check_request(bm, req, wv, wi, ln, data)

    def test_guard_allows_every_captured_path_state(self):
        for p in SEEN_PATHS:
            self.assertTrue(path_seen(p))
            check_request(0x40, 0x6C, 0x0000, 0x0006, 3, p)


class TestClassRequestsOnLinux(unittest.TestCase):
    """snd-usb-audio owns interface 0, so UAC2 class requests fail with EBUSY."""

    def test_hp_gain_gives_alsa_hint(self):
        mock = MockTransport(path=b"\x01\x00\x00", class_busy=True)
        card = AEX(mock)
        card.set_hp_gain("iem", -24)
        self.assertEqual(len(card.warnings), 1)
        self.assertIn("amixer -c AEX sset Speaker -41.05dB", card.warnings[0])

    def test_input_preset_vendor_part_still_done(self):
        mock = MockTransport(path=b"\x00\x01\x01", class_busy=True)
        card = AEX(mock)
        card.set_input_preset("mic")
        self.assertEqual(bytes(mock.path), b"\x00\x00\x00")
        self.assertEqual(len(card.warnings), 1)
        self.assertTrue(all(t.bmRequestType != 0x21 for t in mock.log))

    def test_lineout_volume_gives_alsa_hint(self):
        card = AEX(MockTransport(class_busy=True))
        card.set_lineout_volume(-24)
        self.assertEqual(len(card.warnings), 1)
        self.assertIn("amixer -c AEX sset Speaker -24.0dB", card.warnings[0])


def _run_cli(argv, factory=None):
    lines = []
    kw = {"out": lines.append}
    if factory:
        kw["transport_factory"] = factory
    rc = cli.main(argv, **kw)
    return rc, lines


def writes(state_file):
    """Commands that pass from both the power-on model (00 00 00) and 01 01 01."""
    sf = ["--state-file", state_file]
    return [
        ["filter", "lin-fast"], ["filter", "7"], ["rear-jack", "headphone"], ["rear-jack", "lineout"],
        ["input-source", "spdif"], ["mic-jack", "line"], ["input-preset", "line-in"],
        ["input-preset", "mic"], ["hp-gain", "iem", "--base-db", "-24"], ["rear-volume", "-24"],
        ["dsd-mode", "rear", "dsd64"] + sf, ["dsd-mode", "front", "pcm"] + sf, ["status"],
        ["save"] + sf, ["restore"] + sf,
    ]


class StateDirTest(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp(prefix="aex-ctl-cli-")
        self.file = os.path.join(self.dir, "state.json")
        state.save(self.file, CardState(path=b"\x01\x00\x01", filter=1, dsd={"rear": "pcm"}))
        with open(self.file, "rb") as f:
            self.file_bytes = f.read()

    def tearDown(self):
        shutil.rmtree(self.dir, ignore_errors=True)


class TestDryRun(StateDirTest):
    def test_dry_run_never_opens_the_card(self):
        boom = um.Mock(side_effect=AssertionError("dry run opened the real card"))
        with um.patch.object(transport, "PyUsbTransport", boom):
            for argv in writes(self.file):
                rc, lines = _run_cli(["--dry-run"] + argv)
                self.assertEqual(rc, 0, (argv, lines))
                self.assertIn("(dry run: nothing above was written to the card)", lines)
        boom.assert_not_called()

    def test_dry_run_leaves_the_state_file_alone(self):
        for argv in (["save"], ["dsd-mode", "rear", "dsd128"], ["restore"]):
            rc, lines = _run_cli(["--dry-run"] + argv + ["--state-file", self.file])
            self.assertEqual(rc, 0, (argv, lines))
            with open(self.file, "rb") as f:
                self.assertEqual(f.read(), self.file_bytes, argv)
        rc, lines = _run_cli(["--dry-run", "save", "--state-file", self.file])
        self.assertIn("(dry run: state file not written)", lines)

    def test_dry_run_prints_the_write(self):
        rc, lines = _run_cli(["--dry-run", "filter", "lin-fast"])
        self.assertEqual(rc, 0)
        self.assertIn("[dry-run] WOULD SEND      OUT 40 3e 0048 0100 [58 ba]", lines)

    def test_live_reads_only_read(self):
        """--dry-run --live-reads: the card sees the read steps and no write."""
        for argv in writes(self.file):
            device = MockTransport(ess={0x58: 0xB9}, path=b"\x01\x01\x01")
            before = (dict(device.ess), dict(device.alc), bytes(device.path), bytes(device.dsd_mode))
            with um.patch.object(transport, "PyUsbTransport", lambda: device):
                rc, lines = _run_cli(["--dry-run", "--live-reads"] + argv)
            self.assertEqual(rc, 0, (argv, lines))
            for t in device.log:
                self.assertTrue(is_read_step(t.bmRequestType, t.bRequest), f"{argv}: {t}")
            self.assertEqual(before, (dict(device.ess), dict(device.alc), bytes(device.path),
                                      bytes(device.dsd_mode)))
            self.assertEqual(device.fu, {})

    def test_print_mode_needs_no_card(self):
        boom = um.Mock(side_effect=AssertionError("opened"))
        rc, lines = _run_cli(["hp-gain", "mid", "--base-db", "-24", "--print"], factory=boom)
        self.assertEqual(rc, 0)
        self.assertIn("-28.87 dB", lines[0])
        self.assertIn("0xe322", lines[0])   # = c07 capture (Mid at -24 dB)
        self.assertNotIn("not yet captured", lines[0])
        boom.assert_not_called()

    def test_cli_refusals_open_nothing(self):
        boom = um.Mock(side_effect=AssertionError("opened"))
        for argv in (["filter", "9"], ["hp-gain", "low", "--base-db", "3"]):
            rc, _ = _run_cli(argv, factory=boom)
            self.assertEqual(rc, 2)
        rc, lines = _run_cli(["--dry-run", "dsd-mode", "coax", "dsd64"])
        self.assertEqual(rc, 1)
        self.assertIn("refused", lines[-1])
        boom.assert_not_called()

    def test_rear_volume_print_and_refusals(self):
        boom = um.Mock(side_effect=AssertionError("opened"))
        rc, lines = _run_cli(["rear-volume", "-127.5", "--print"], factory=boom)
        self.assertEqual(rc, 0)
        self.assertIn("0x8080", lines[0])
        for bad in ("0.5", "-128", "-0.25"):
            rc, _ = _run_cli(["rear-volume", bad], factory=boom)
            self.assertEqual(rc, 2, bad)
        boom.assert_not_called()

    def test_restore_refuses_missing_or_bad_file_before_opening(self):
        boom = um.Mock(side_effect=AssertionError("opened"))
        missing = os.path.join(self.dir, "none.json")
        rc, lines = _run_cli(["restore", "--state-file", missing], factory=boom)
        self.assertEqual(rc, 2)
        self.assertIn("aex-ctl save", lines[-1])
        with open(self.file, "w") as f:
            f.write('{"format": 1, "path": "00 01 00"}')
        rc, lines = _run_cli(["restore", "--state-file", self.file], factory=boom)
        self.assertEqual(rc, 2)
        boom.assert_not_called()


class TestCliOnMockCard(StateDirTest):
    """Real (non-dry-run) CLI runs against a mock card."""

    def run_on(self, device, argv):
        return _run_cli(argv, factory=lambda args, printer=None: device)

    def test_split_and_preset_commands(self):
        dev = MockTransport()
        for argv, want in ((["mic-jack", "line"], b"\x00\x00\x01"),
                           (["input-source", "line"], b"\x00\x01\x01"),
                           (["input-source", "spdif"], b"\x00\x00\x01"),
                           (["mic-jack", "mic"], b"\x00\x00\x00"),
                           (["input-preset", "line-in"], b"\x00\x01\x01"),
                           (["input-preset", "mic"], b"\x00\x00\x00")):
            rc, lines = self.run_on(dev, argv)
            self.assertEqual(rc, 0, (argv, lines))
            self.assertEqual(bytes(dev.path), want, argv)
            self.assertIn(want.hex(" "), lines[0])
        rc, lines = self.run_on(dev, ["input-source", "line"])   # from 00 00 00: 01 00 unseen
        self.assertEqual(rc, 1)
        self.assertIn("refused", lines[-1])
        self.assertEqual(bytes(dev.path), b"\x00\x00\x00")

    def test_status_shows_the_three_bytes(self):
        rc, lines = self.run_on(MockTransport(path=b"\x00\x00\x01"), ["status"])
        self.assertEqual(rc, 0)
        text = "\n".join(lines)
        self.assertIn("Input 3 source : S/PDIF in (optical)", text)
        self.assertIn("Mic jack mode  : line level", text)
        self.assertIn("Input preset   : none", text)
        self.assertIn("Path bytes     : 00 00 01", text)

    def test_getters(self):
        dev = MockTransport(path=b"\x01\x01\x01")
        for argv, want in ((["input-source"], "line"), (["mic-jack"], "line"),
                           (["input-preset"], "line-in"), (["rear-jack"], "headphone")):
            rc, lines = self.run_on(dev, argv)
            self.assertEqual((rc, lines), (0, [want]), argv)
        self.assertEqual(path_writes(dev), [])

    def test_save_dsd_restore_round_trip(self):
        sf = ["--state-file", os.path.join(self.dir, "new", "state.json")]
        card_a = MockTransport(ess={0x58: 0xBE}, path=b"\x00\x01\x01")
        rc, lines = self.run_on(card_a, ["dsd-mode", "rear", "dsd64"] + sf)
        self.assertEqual(rc, 0, lines)
        self.assertIn("DSD intent recorded", lines[-1])
        rc, lines = self.run_on(card_a, ["save"] + sf)
        self.assertEqual(rc, 0, lines)
        self.assertEqual(state.load(sf[1]), CardState(path=b"\x00\x01\x01", filter=6, dsd={"rear": "dsd64"}))
        # S3: the card reads 00 00 00 and its DAC mute bits are set (c14).
        card_b = MockTransport(ess={0x56: 0x03}, path=b"\x00\x00\x00", dsd_mode=b"\x00\x00\x00\xff")
        rc, lines = self.run_on(card_b, ["restore"] + sf)
        self.assertEqual(rc, 0, lines)
        self.assertEqual(bytes(card_b.path), b"\x00\x01\x01")
        self.assertEqual(card_b.ess[0x58], 0xBE)
        self.assertEqual(card_b.ess[0x56], 0x00)
        self.assertEqual(bytes(card_b.dsd_mode), b"\x00\x00\x00\xff")   # PCM only
        self.assertTrue(any("restored as pcm" in line for line in lines), lines)

    def test_save_keeps_dsd_intent_and_survives_a_bad_old_file(self):
        rc, _ = self.run_on(MockTransport(path=b"\x01\x00\x00"), ["save", "--state-file", self.file])
        self.assertEqual(rc, 0)
        self.assertEqual(state.load(self.file), CardState(path=b"\x01\x00\x00", filter=0, dsd={"rear": "pcm"}))
        with open(self.file, "w") as f:
            f.write("not json")
        rc, lines = self.run_on(MockTransport(), ["save", "--state-file", self.file])
        self.assertEqual(rc, 0)
        self.assertTrue(any("DSD intent not carried over" in line for line in lines), lines)
        self.assertEqual(state.load(self.file), CardState(path=b"\x00\x00\x00", filter=0))

    def test_default_state_file_follows_xdg(self):
        rc, _ = self.run_on(MockTransport(), ["save"])
        self.assertEqual(rc, 0)
        self.assertTrue(os.path.exists(os.path.join(os.environ["XDG_STATE_HOME"], "aex-ctl", "state.json")))


if __name__ == "__main__":
    unittest.main()


class TestRestoreIfSaved(unittest.TestCase):
    """The boot/plug-in and resume hooks run 'aex-ctl restore --if-saved': silent, exit 0,
    and no card access when nothing was saved or the card is absent."""

    def test_no_state_file(self):
        def factory(args, printer=None):
            raise AssertionError("must not open the card")
        rc, lines = _run_cli(["restore", "--if-saved", "--state-file", "/nonexistent/aex/state.json"],
                             factory)
        self.assertEqual((rc, lines), (0, []))
        rc, lines = _run_cli(["restore", "--state-file", "/nonexistent/aex/state.json"], factory)
        self.assertEqual(rc, 2)

    def test_no_card(self):
        d = tempfile.mkdtemp()
        try:
            sf = os.path.join(d, "state.json")
            with open(sf, "w") as f:
                f.write('{"format": 1, "path": "00 01 01"}')

            def factory(args, printer=None):
                raise transport.TransportError("Sound Blaster AE-X (041e:32b6) not found on USB")
            self.assertEqual(_run_cli(["restore", "--if-saved", "--state-file", sf], factory), (0, []))
            self.assertEqual(_run_cli(["restore", "--state-file", sf], factory)[0], 1)
        finally:
            shutil.rmtree(d, ignore_errors=True)
