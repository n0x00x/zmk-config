#!/usr/bin/env python3
"""Daily counts of Bluetooth link drops between the Mac and the Cradio left half.

Reads the macOS unified log (bluetoothd, read only) and saves one summary per
finished day. A summary holds counts only.

  bledrops.py update [--force] [--window-days N]
                                 summarize finished days the log still holds
  bledrops.py report [--days N] [--since YYYY-MM-DD]
                                 per day table, and before/after counts around
                                 the --since date

Summaries go to ~/Library/Logs/zmk-hang/stats/ble-YYYYMMDD.json.

What the log shows. When the link ends, bluetoothd writes a line
"disconnection complete reason N" and, about 2 ms later on the same thread, a
line "Device disconnected" that names the keyboard. The reason code is the Mac
side view. 708 is a link timeout, which is the drop we count. A "Device ready"
line marks the link coming back.

What the log cannot show. It carries no cause for a deliberate disconnect such
as Mac sleep or a profile switch, so any reason other than 708 is listed as
"other reason" and not counted as a drop. A day with no keyboard lines at all
may mean the keyboard was off or on another profile, or that macOS already
purged the day. All of these read as "no data". The log keeps only a few days
of these lines, so run update at least once a day.
"""
import argparse
import collections
import datetime
import glob
import json
import os
import re
import subprocess
import sys
import tempfile

LOG_DIR = os.path.expanduser("~/Library/Logs/zmk-hang")
STATS_DIR = os.path.join(LOG_DIR, "stats")
SUMMARY_NAME = "ble-{day}.json"
SCHEMA = 1
KEYBOARD = "Nik_keyb"
LOG_BIN = "/usr/bin/log"
WINDOW_DAYS = 14
LOG_TIMEOUT_S = 900
# Reason codes seen in the Mac log. 708 follows the keyboard side HCI reason 0x24.
DROP_REASONS = frozenset({"708"})
# The reason line and the keyboard line come from one thread within this time.
REASON_PAIR_S = 1.0
# A day whose keyboard lines span less than this many hours is flagged in the report.
SHORT_SPAN_H = 12
PREDICATE = ('subsystem == "com.apple.bluetooth" AND '
             f'(eventMessage CONTAINS "{KEYBOARD}" OR eventMessage CONTAINS "disconnection complete reason")')

STAMP = re.compile(r"^(\d{4})-(\d\d)-(\d\d) (\d\d):(\d\d):(\d\d)\.(\d+) \S+ \S+\[\d+:([0-9a-f]+)\]")
REASON = re.compile(r"disconnection complete reason (\d+) .*localRole=Central")
DOWN = re.compile(r"Device disconnected - \{.*devicename: " + KEYBOARD + r"[,}]")
UP = re.compile(r"Device (?:ready|connected) - \{.*devicename: " + KEYBOARD + r"[,}]")


def parse_stamp(line: str):
    """Return (datetime, thread) for a compact log line, or None for any other line."""
    m = STAMP.match(line)
    if not m:
        return None
    y, mo, d, h, mi, s, frac, tid = m.groups()
    t = datetime.datetime(int(y), int(mo), int(d), int(h), int(mi), int(s), int((frac + "000000")[:6]))
    return t, tid


class DayCounter:
    """Counts keyboard link events for one day. Feed lines in time order."""

    def __init__(self):
        self.lines = 0
        self.first = self.last = None
        self.connects = 0
        self.disconnects = 0
        self.by_reason = collections.Counter()
        self.longest_gap_s = None
        self.up = False
        self.down_at = None
        self.reason = None      # (time, thread, code) of the latest Central reason line

    def feed(self, line: str, t: datetime.datetime, tid: str) -> None:
        m = REASON.search(line)
        if m:
            self.reason = (t, tid, m.group(1))
            return
        if KEYBOARD not in line:
            return
        self.lines += 1
        self.first = self.first or t
        self.last = t
        if DOWN.search(line):
            code = "unknown"
            if self.reason and self.reason[1] == tid and 0 <= (t - self.reason[0]).total_seconds() <= REASON_PAIR_S:
                code = self.reason[2]
            self.disconnects += 1
            self.by_reason[code] += 1
            self.up = False
            self.down_at = t
        elif UP.search(line):
            # "connected" and "ready" can both appear for one link. Count the first one.
            if not self.up:
                self.connects += 1
                self.up = True
                if self.down_at is not None:
                    gap = (t - self.down_at).total_seconds()
                    self.longest_gap_s = max(self.longest_gap_s or 0.0, gap)
                    self.down_at = None

    def result(self, day: str) -> dict:
        drops = sum(v for k, v in self.by_reason.items() if k in DROP_REASONS)
        return {
            "schema": SCHEMA,
            "day": day,
            "keyboard_lines": self.lines,
            "first_seen": self.first.strftime("%H:%M") if self.first else None,
            "last_seen": self.last.strftime("%H:%M") if self.last else None,
            "connects": self.connects,
            "disconnects": self.disconnects,
            "drops": drops,
            "by_reason": dict(sorted(self.by_reason.items())),
            "longest_gap_s": None if self.longest_gap_s is None else round(self.longest_gap_s, 3),
        }


def summarize_lines(lines, today: str) -> dict:
    """Group log lines by day and return {YYYYMMDD: summary} for days before today.

    Days with no keyboard line are left out. Their absence is how "no data" is stored.
    """
    counters = collections.defaultdict(DayCounter)
    for line in lines:
        st = parse_stamp(line)
        if not st:
            continue
        t, tid = st
        counters[t.strftime("%Y%m%d")].feed(line, t, tid)
    return {day: c.result(day) for day, c in sorted(counters.items()) if c.lines and day < today}


def read_log(window_days: int) -> list:
    """Run /usr/bin/log read only and return its lines. Raises OSError when it fails."""
    cmd = [LOG_BIN, "show", "--info", "--debug", "--last", f"{window_days}d",
           "--style", "compact", "--predicate", PREDICATE]
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=LOG_TIMEOUT_S, errors="replace")
    except subprocess.TimeoutExpired as e:
        raise OSError(f"log show timed out after {LOG_TIMEOUT_S} s") from e
    if proc.returncode != 0:
        raise OSError(f"log show exit {proc.returncode}: {proc.stderr.strip()[:200]}")
    return proc.stdout.splitlines()


def write_json_atomic(path: str, data: dict) -> None:
    fd, tmp = tempfile.mkstemp(dir=os.path.dirname(path), prefix=".ble-")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=1, sort_keys=True)
        os.chmod(tmp, 0o600)
        os.replace(tmp, path)
    except BaseException:
        try:
            os.remove(tmp)
        except OSError:
            pass
        raise


def update(lines, stats_dir: str, today: str, window_days: int, force: bool = False) -> list:
    """Write a summary for each finished day in lines. Return notes."""
    summaries = summarize_lines(lines, today)
    # The oldest day in the window may start part way through, so it is not final.
    cutoff = (datetime.datetime.strptime(today, "%Y%m%d") - datetime.timedelta(days=window_days)).strftime("%Y%m%d")
    os.makedirs(stats_dir, mode=0o700, exist_ok=True)
    notes = []
    for day, summary in summaries.items():
        out = os.path.join(stats_dir, SUMMARY_NAME.format(day=day))
        if day <= cutoff:
            notes.append(f"skipped {day}: window starts part way through the day")
        elif os.path.exists(out) and not force:
            notes.append(f"kept {day}")
        else:
            write_json_atomic(out, summary)
            notes.append(f"wrote {day}: {summary['connects']} connects, {summary['disconnects']} disconnects, "
                         f"{summary['drops']} drops")
    return notes


def load_summaries(stats_dir: str) -> tuple:
    summaries, notes = {}, []
    for path in sorted(glob.glob(os.path.join(stats_dir, SUMMARY_NAME.format(day="*")))):
        try:
            with open(path, encoding="utf-8") as f:
                data = json.load(f)
        except (OSError, ValueError) as e:
            notes.append(f"unreadable {os.path.basename(path)}: {e}")
            continue
        if data.get("schema") != SCHEMA or "day" not in data:
            notes.append(f"skipped {os.path.basename(path)}: schema {data.get('schema')}")
            continue
        summaries[data["day"]] = data
    return summaries, notes


def to_date(day: str) -> datetime.date:
    return datetime.datetime.strptime(day, "%Y%m%d").date()


def span_hours(s: dict) -> float:
    def minutes(hhmm: str) -> int:
        h, m = hhmm.split(":")
        return int(h) * 60 + int(m)
    return (minutes(s["last_seen"]) - minutes(s["first_seen"])) / 60


def row(day: str, s) -> str:
    if s is None:
        return f"{day}  no data"
    gap = "-" if s["longest_gap_s"] is None else f"{s['longest_gap_s']:.1f} s"
    other = sum(v for k, v in s["by_reason"].items() if k not in DROP_REASONS)
    seen = f"{s['first_seen']}-{s['last_seen']}"
    if span_hours(s) < SHORT_SPAN_H:
        seen += f"  (under {SHORT_SPAN_H} h seen, count is a floor)"
    return (f"{day}  {s['connects']:8d} {s['disconnects']:12d} {s['drops']:6d} {other:6d}  {gap:>9s}  {seen}")


def period(summaries: list) -> str:
    if not summaries:
        return "no data"
    drops = sum(s["drops"] for s in summaries)
    return f"{drops} drops over {len(summaries)} day(s) with data, {drops / len(summaries):.1f} per day"


def report(summaries: dict, days: int, since: str = None, today: str = None) -> str:
    """Table of the last `days` finished days and, with since, a before/after count."""
    if not summaries:
        return "no data: run bledrops.py update first"
    today_d = to_date(today) if today else datetime.date.today()
    end = today_d - datetime.timedelta(days=1)
    out = ["day         connects disconnects  drops  other  longest gap  seen",
           "(drops are reason 708, other is any other reason)"]
    for i in range(days - 1, -1, -1):
        day = (end - datetime.timedelta(days=i)).strftime("%Y%m%d")
        out.append(row(day, summaries.get(day)))
    if since:
        cut = since.replace("-", "")
        before = [s for d, s in sorted(summaries.items()) if d < cut]
        after = [s for d, s in sorted(summaries.items()) if d >= cut]
        out.append(f"Before {since}: {period(before)}")
        out.append(f"From {since}: {period(after)}")
        if not before or not after:
            out.append("No comparison yet: one side has no days with data.")
    out.append("A day marked no data has no keyboard line in the Mac log. It is not a day with zero drops.")
    out.append("The log cannot tell a sleep or profile switch from a drop. Only reason 708 counts as a drop.")
    return "\n".join(out)


def valid_date(text: str) -> str:
    try:
        datetime.datetime.strptime(text, "%Y-%m-%d")
    except ValueError as e:
        raise argparse.ArgumentTypeError(f"expected YYYY-MM-DD: {e}")
    return text


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="command", required=True)
    up = sub.add_parser("update", help="summarize finished days")
    up.add_argument("--force", action="store_true", help="rewrite summaries that already exist")
    up.add_argument("--window-days", type=int, default=WINDOW_DAYS)
    rp = sub.add_parser("report", help="show the summarized days")
    rp.add_argument("--days", type=int, default=7)
    rp.add_argument("--since", type=valid_date, help="compare days before and from this date")
    args = ap.parse_args(argv)
    if args.command == "update":
        try:
            lines = read_log(max(1, args.window_days))
            notes = update(lines, STATS_DIR, datetime.date.today().strftime("%Y%m%d"),
                           max(1, args.window_days), args.force)
        except OSError as e:
            print(f"failed: {e}", file=sys.stderr)
            return 1
        print("\n".join(notes) if notes else "no finished day with keyboard lines in the log")
        return 0
    summaries, notes = load_summaries(STATS_DIR)
    for note in notes:
        print(note, file=sys.stderr)
    print(report(summaries, max(1, args.days), args.since))
    return 0 if summaries else 1


if __name__ == "__main__":
    sys.exit(main())
