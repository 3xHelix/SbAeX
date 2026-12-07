"""Each control, run against MockTransport, must send exactly what Windows sent.

Captures: tests/captures/*.ctl.pcapng = the TestRig USBPcap captures trimmed to
control transfers (tools/trim_captures.py). Click times are from the decodes in
the capture notes; each window holds exactly one Nexus click.
"""

import os
import unittest

from aexctl.controls import AEX, CardState, lineout_volume_raw
from aexctl.mock import MockTransport
from aexctl.pcap import read_control_transfers, window
from aexctl.transport import FW_PATH, PATH_INPUTS_SEEN, RefusedRequest, check_request

HERE = os.path.dirname(os.path.abspath(__file__))


def capture(name):
    return read_control_transfers(os.path.join(HERE, "captures", name + ".ctl.pcapng"))


class CaptureTest(unittest.TestCase):
    def assertWindow(self, mock, cap, start, end, run):
        """Run ``run`` and compare the transfers it made with the capture window."""
        mock.log.clear()
        run()
        expected = window(cap, start, end)
        self.assertTrue(expected, f"empty capture window {start}-{end}")
        got = [str(t) for t in mock.log]
        want = [str(t) for t in expected]
        self.assertEqual(got, want)


class TestFilterC01(CaptureTest):
    def test_three_clicks(self):
        cap = capture("c01-filter")
        mock = MockTransport(ess={0x58: 0xB8})
        card = AEX(mock)
        self.assertWindow(mock, cap, 10.0, 11.0, lambda: card.set_filter(0))   # Minimum Phase (already)
        self.assertWindow(mock, cap, 17.0, 18.0, lambda: card.set_filter(2))   # Linear Phase Fast Roll-Off
        self.assertWindow(mock, cap, 26.0, 27.0, lambda: card.set_filter(0))   # back to Minimum Phase
        self.assertEqual(mock.ess[0x58], 0xB8)


class TestRearJackAndGainC02(CaptureTest):
    def test_sequence(self):
        cap = capture("c02-hpgain")
        mock = MockTransport(alc={0x0103: 0xF3}, path=b"\x00\x00\x00")
        card = AEX(mock)
        self.assertWindow(mock, cap, 35.0, 36.0, lambda: card.set_rear_jack("headphone"))
        self.assertEqual(bytes(mock.path), b"\x01\x00\x00")
        # Nexus clicks IEM, High, Low with Windows' volume at -24 dB.
        self.assertWindow(mock, cap, 41.0, 42.0, lambda: card.set_hp_gain("iem", -24, check_jack=False))
        self.assertWindow(mock, cap, 47.0, 48.0, lambda: card.set_hp_gain("high", -24, check_jack=False))
        self.assertWindow(mock, cap, 52.0, 53.0, lambda: card.set_hp_gain("low", -24, check_jack=False))
        # Between the clicks ALC 0x0103 went f3 -> c3 with no control transfer in the
        # capture (the card changes it itself); mirror that before the last click.
        mock.alc[0x0103] = 0xC3
        self.assertWindow(mock, cap, 56.0, 57.0, lambda: card.set_rear_jack("lineout"))
        self.assertEqual(bytes(mock.path), b"\x00\x00\x00")
        self.assertEqual(mock.ess[0x56], 0x00)

    def test_rear_jack_is_ten_transfers(self):
        cap = capture("c02-hpgain")
        self.assertEqual(len(window(cap, 35.0, 36.0)), 10)


class TestInputPresetC03(CaptureTest):
    def test_linein_then_mic(self):
        """Nexus' Microphone / Line-In switch = input-preset, follow-ups included."""
        cap = capture("c03-micjack")
        mock = MockTransport(path=b"\x00\x00\x00")
        card = AEX(mock)
        self.assertWindow(mock, cap, 10.0, 11.0, lambda: card.set_input_preset("line-in"))
        self.assertEqual(bytes(mock.path), b"\x00\x01\x01")
        self.assertWindow(mock, cap, 20.0, 21.0, lambda: card.set_input_preset("mic"))
        self.assertEqual(bytes(mock.path), b"\x00\x00\x00")


class TestPathValuesC02C03C14(unittest.TestCase):
    def test_allowed_path_values_are_exactly_the_captured_ones(self):
        """The guard's path values = every value Windows wrote in c02, c03 and c14."""
        written = set()
        for name in ("c02-hpgain", "c03-micjack", "c14-sleep"):
            for ct in capture(name):
                t = ct.transfer
                if (t.bmRequestType, t.bRequest, t.wIndex) == (0x40, 0x6C, FW_PATH):
                    written.add(t.data)
        allowed = {bytes([b0]) + b12 for b0 in (0, 1) for b12 in PATH_INPUTS_SEEN}
        self.assertEqual(written, allowed)
        self.assertNotIn(b"\x01\x00", {w[1:] for w in written})   # never seen: never sent


class TestRestoreC14(unittest.TestCase):
    def test_restore_ends_like_windows_resume(self):
        """restore = the filter RMW, then exactly Windows' last resume step (c14): ESS 0x56
        mute, ALC 0x0103 |= 0x30, path write 00 00 01, ESS 0x56 unmute. The mock starts in the
        state Windows' reads show there (0x56 = 03 after S3, ALC c3, path 01 00 01)."""
        cap = capture("c14-sleep")
        mock = MockTransport(ess={0x56: 0x03, 0x58: 0xB8}, alc={0x0103: 0xC3}, path=b"\x01\x00\x01")
        AEX(mock).apply_state(CardState(path=b"\x00\x00\x01", filter=0))
        want = window(cap, 20.434, 20.452) + window(cap, 20.465, 20.481)
        self.assertEqual(len(want), 3 + 10)
        self.assertEqual([str(t) for t in mock.log], [str(t) for t in want])
        self.assertEqual(mock.ess[0x56], 0x00)

    def test_card_reads_000_after_s3(self):
        """The first path read after resume answers 00 00 00: the card forgot its state."""
        first = [ct for ct in capture("c14-sleep") if ct.time > 20 and ct.transfer.bRequest == 0x6D][0]
        self.assertEqual(first.transfer.data, b"\x00\x00\x00")


class TestLineOutVolumeC21(unittest.TestCase):
    # c21: the "Speakers" endpoint (rear jack Line-Out) stepped by sweep.ps1, then back to -1.5 dB.
    SWEEP_DB = [-3.0 * i for i in range(21)] + [-70, -80, -90, -100, -110, -127.5, -1.5]

    def test_sweep_is_db_times_256(self):
        cap = [ct for ct in capture("c21-volsweep") if ct.time >= 7.0]
        steps = [ct for ct in cap if ct.transfer.bRequest == 0x01 and ct.transfer.wValue == 0x0201]
        self.assertEqual(len(steps), len(self.SWEEP_DB))
        for db, ct in zip(self.SWEEP_DB, steps):
            mock = MockTransport()
            AEX(mock).set_lineout_volume(db, check_jack=False)
            want = window(cap, ct.time, ct.time + 0.1)
            self.assertEqual([str(t) for t in mock.log], [str(t) for t in want], f"{db} dB")

    def test_end_points(self):
        self.assertEqual(lineout_volume_raw(0) & 0xFFFF, 0x0000)
        self.assertEqual(lineout_volume_raw(-127.5) & 0xFFFF, 0x8080)


class TestDsdModeC04C05(CaptureTest):
    def test_rear_pcm_matches_c05(self):
        cap = capture("c05-dsd-native")
        mock = MockTransport()
        self.assertWindow(mock, cap, 9.86, 9.87, lambda: AEX(mock).set_dsd_mode("rear", "pcm"))
        self.assertEqual(mock.log[0].data, b"\xff\x00\xff\xff")

    def test_front_pcm_matches_c04(self):
        cap = capture("c04-dsdtest")
        mock = MockTransport()
        # The mic re-assert round follows 1.5 ms later (capture stream start), so the window is tight.
        self.assertWindow(mock, cap, 21.884, 21.885, lambda: AEX(mock).set_dsd_mode("front", "pcm"))
        self.assertEqual(mock.log[0].data, b"\x00\xff\xff\xff")

    def test_captured_6c_wIndex0_values_pass_the_guard(self):
        seen = set()
        for name in ("c04-dsdtest", "c05-dsd-native"):
            for ct in capture(name):
                t = ct.transfer
                if (t.bmRequestType, t.bRequest, t.wIndex) == (0x40, 0x6C, 0):
                    check_request(t.bmRequestType, t.bRequest, t.wValue, t.wIndex, t.wLength, t.data)
                    seen.add(t.data)
        self.assertEqual(seen, {b"\x00\xff\xff\xff", b"\xff\x00\xff\xff"})

    def test_hda_probe_from_c05_is_refused(self):
        """40 58 / C0 59 wValue 0x38: the AE-X STALLs it; never sent."""
        probes = [ct for ct in capture("c05-dsd-native") if ct.transfer.bRequest in (0x58, 0x59)]
        self.assertTrue(probes)
        for ct in probes:
            t = ct.transfer
            if t.bRequest == 0x59:
                self.assertEqual(ct.status, 0xC0000004)   # USBD_STATUS_STALL_PID
            with self.assertRaises(RefusedRequest):
                check_request(t.bmRequestType, t.bRequest, t.wValue, t.wIndex, t.wLength,
                              None if t.is_in else t.data)


class TestGuardCoversEveryCapturedControlTransfer(unittest.TestCase):
    def test_tool_transfers_subset_of_windows(self):
        """Every request shape the tool can send appears in a capture."""
        shapes = set()
        for name in ("c01-filter", "c02-hpgain", "c03-micjack", "c04-dsdtest", "c05-dsd-native",
                     "c14-sleep", "c21-volsweep"):
            for ct in capture(name):
                t = ct.transfer
                shapes.add((t.bmRequestType, t.bRequest, t.wValue, t.wIndex, t.wLength))
        mock = MockTransport()
        card = AEX(mock)
        card.status()
        for f in range(8):
            card.set_filter(f)
        for m in ("headphone", "lineout"):
            card.set_rear_jack(m)
        for p in ("line-in", "mic"):
            card.set_input_preset(p)
        card.set_mic_jack("line")
        card.set_input_source("line")
        card.set_input_source("spdif")
        card.set_mic_jack("mic")
        for g in ("iem", "low", "mid", "high"):
            card.set_hp_gain(g, -20)
        card.set_lineout_volume(-20)
        card.set_dsd_mode("rear", "pcm")
        card.set_dsd_mode("front", "pcm")
        card.set_dsd_mode("coax", "pcm")
        card.apply_state(card.read_state({"rear": "pcm"}))
        for t in mock.log:
            self.assertIn((t.bmRequestType, t.bRequest, t.wValue, t.wIndex, t.wLength), shapes, str(t))


if __name__ == "__main__":
    unittest.main()
