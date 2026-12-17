"""Tests for tools/bledrops.py. Uses real sample lines from fixtures/ and a temporary folder.

Run: python3 tools/test_bledrops.py
BLEDROPS_MODULE=path/to/copy.py runs the same tests against another copy.
"""
import importlib.util
import os
import stat
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
_path = os.environ.get("BLEDROPS_MODULE", os.path.join(HERE, "bledrops.py"))
_spec = importlib.util.spec_from_file_location("bledrops", _path)
bd = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(bd)

FIXTURE = os.path.join(HERE, "fixtures", "bledrops-sample.log")
FIXTURE_DAY = "20261217"


def fixture_lines(day: str = "2026-12-17"):
    with open(FIXTURE, encoding="utf-8") as f:
        return [ln.rstrip("\n").replace("2026-12-17", day, 1) for ln in f if ln.strip()]


class ParseTests(unittest.TestCase):
    def test_fixture_counts(self):
        s = bd.summarize_lines(fixture_lines(), "20261218")[FIXTURE_DAY]
        self.assertEqual(s["disconnects"], 5)
        self.assertEqual(s["drops"], 5)
        self.assertEqual(s["by_reason"], {"708": 5})
        self.assertEqual(s["connects"], 5)
        self.assertEqual((s["first_seen"], s["last_seen"]), ("01:22", "06:09"))

    def test_longest_gap_is_disconnect_to_ready(self):
        s = bd.summarize_lines(fixture_lines(), "20261218")[FIXTURE_DAY]
        # The gaps are 0.878, 0.818, 0.820, 0.589 and 0.576 s.
        self.assertAlmostEqual(s["longest_gap_s"], 0.878, places=3)

    def test_today_is_not_finished(self):
        self.assertEqual(bd.summarize_lines(fixture_lines(), FIXTURE_DAY), {})

    def test_day_with_no_lines_is_absent(self):
        lines = fixture_lines("2026-12-15") + fixture_lines("2026-12-17")
        days = bd.summarize_lines(lines, "20261218")
        self.assertEqual(sorted(days), ["20261215", "20261217"])
        self.assertNotIn("20261216", days)

    def test_unrelated_lines_are_ignored(self):
        other = ('2026-12-17 09:00:00.100 Df bluetoothd[767:aaaaaa] [com.apple.bluetooth:Server.LE.Connection] '
                 'LE ConnManager disconnection complete reason 719 address=<private> localRole=Peripheral wakeUp=No')
        other_dev = ('2026-12-17 09:00:00.101 Df bluetoothd[767:aaaaaa] [com.apple.bluetooth:Server.TimeLine.Device] '
                     'Device disconnected - {cbuuid: X, devicename: Other_kb, lmHandle: 0x1, result: 307}')
        s = bd.summarize_lines(fixture_lines() + [other, other_dev], "20261218")[FIXTURE_DAY]
        self.assertEqual(s["disconnects"], 5)

    def test_other_reason_is_not_a_drop(self):
        lines = [
            '2026-12-16 10:00:00.000 Df bluetoothd[767:bb] [x] LE ConnManager disconnection complete reason 534 '
            'address=<private> localRole=Central wakeUp=No encrypted:1 timeOffsetInMs:0',
            '2026-12-16 10:00:00.002 Df bluetoothd[767:bb] [x] Device disconnected - {cbuuid: X, '
            'devicename: Nik_keyb, lmHandle: 0x1, result: 307}',
        ]
        s = bd.summarize_lines(lines, "20261217")["20261216"]
        self.assertEqual((s["disconnects"], s["drops"], s["by_reason"]), (1, 0, {"534": 1}))

    def test_reason_from_another_thread_is_not_paired(self):
        lines = [
            '2026-12-16 10:00:00.000 Df bluetoothd[767:aa] [x] LE ConnManager disconnection complete reason 708 '
            'address=<private> localRole=Central wakeUp=No encrypted:1 timeOffsetInMs:0',
            '2026-12-16 10:00:00.002 Df bluetoothd[767:bb] [x] Device disconnected - {cbuuid: X, '
            'devicename: Nik_keyb, lmHandle: 0x1, result: 307}',
        ]
        s = bd.summarize_lines(lines, "20261217")["20261216"]
        self.assertEqual((s["drops"], s["by_reason"]), (0, {"unknown": 1}))


class FilesTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.stats = os.path.join(self.tmp.name, "stats")

    def tearDown(self):
        self.tmp.cleanup()

    def test_update_writes_private_summary_and_keeps_it(self):
        notes = bd.update(fixture_lines(), self.stats, "20261218", 14)
        out = os.path.join(self.stats, "ble-20261217.json")
        self.assertEqual(stat.S_IMODE(os.stat(out).st_mode), 0o600)
        self.assertTrue(notes[0].startswith("wrote 20261217: 5 connects, 5 disconnects, 5 drops"))
        with open(out, "w") as f:
            f.write('{"marker": 1}')
        self.assertEqual(bd.update(fixture_lines(), self.stats, "20261218", 14), ["kept 20261217"])
        bd.update(fixture_lines(), self.stats, "20261218", 14, force=True)
        loaded, _ = bd.load_summaries(self.stats)
        self.assertEqual(loaded[FIXTURE_DAY]["drops"], 5)

    def test_oldest_window_day_is_skipped(self):
        notes = bd.update(fixture_lines(), self.stats, "20261231", 14)
        self.assertEqual(notes, ["skipped 20261217: window starts part way through the day"])
        self.assertFalse(os.path.exists(self.stats) and os.listdir(self.stats))


class ReportTests(unittest.TestCase):
    def summaries(self):
        lines = fixture_lines("2026-12-14") + fixture_lines("2026-12-17")
        return bd.summarize_lines(lines, "20261218")

    def test_day_without_data_says_no_data(self):
        text = bd.report(self.summaries(), 4, today="20261218")
        self.assertIn("20261216  no data", text)
        self.assertIn("20261215  no data", text)
        self.assertNotIn("20261216  0", text)
        self.assertRegex(text, r"20261217 +5 +5 +5 +0")

    def test_short_span_is_flagged(self):
        text = bd.report(self.summaries(), 4, today="20261218")
        self.assertRegex(text, r"20261217 .*01:22-06:09  \(under 12 h seen")

    def test_before_after(self):
        text = bd.report(self.summaries(), 4, since="2026-12-16", today="20261218")
        self.assertIn("Before 2026-12-16: 5 drops over 1 day(s) with data, 5.0 per day", text)
        self.assertIn("From 2026-12-16: 5 drops over 1 day(s) with data, 5.0 per day", text)

    def test_after_with_no_days_is_no_data(self):
        text = bd.report(self.summaries(), 4, since="2026-12-18", today="20261219")
        self.assertIn("From 2026-12-18: no data", text)
        self.assertIn("No comparison yet", text)

    def test_report_states_the_limit(self):
        self.assertIn("cannot tell a sleep or profile switch", bd.report(self.summaries(), 2, today="20261218"))

    def test_empty_stats_is_no_data(self):
        self.assertTrue(bd.report({}, 3).startswith("no data"))


if __name__ == "__main__":
    unittest.main()
