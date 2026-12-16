"""Parsing tests (1-20) for alerts.py.

Run from the project folder:  python -m unittest -v
Decision ids in brackets (D2, D7, ...) refer to the decisions log.
"""
import datetime
import io
import os
import tempfile
import unittest

import alerts

HEADER = "date,host,used_gb,total_gb,inode_pct\n"


def day(date_str, used, total, inode):
    """Shortcut for building an expected Day."""
    return alerts.Day(datetime.date.fromisoformat(date_str), used, total, inode)


def row(date="2026-09-01", host="db-prod-01", used="740", total="1000", inode="62"):
    """A valid CSV row as csv.DictReader would give it; override one field per test."""
    return {"date": date, "host": host, "used_gb": used,
            "total_gb": total, "inode_pct": inode}


def parse(csv_text):
    """Run parse_usage on a string; return (series, warnings)."""
    warnings = []
    series = alerts.parse_usage(io.StringIO(csv_text), warnings.append)
    return series, warnings


# ---------------------------------------------------------------- tests 1-2
class TestParseNumber(unittest.TestCase):

    def test_01_valid_numbers(self):
        self.assertEqual(alerts.parse_number("740"), 740.0)
        self.assertEqual(alerts.parse_number("740.5"), 740.5)
        self.assertEqual(alerts.parse_number(" 740 "), 740.0)

    def test_02_invalid_numbers_return_none(self):  # [D7]
        for text in ["", "   ", "abc", "nan", "NaN", "inf", "-inf", "1e999"]:
            with self.subTest(text=text):
                self.assertIsNone(alerts.parse_number(text))


# ---------------------------------------------------------------- tests 3-8
class TestParseRow(unittest.TestCase):

    def run_row(self, r):
        warnings = []
        result = alerts.parse_row(r, 2, warnings.append)
        return result, warnings

    def test_03_valid_row_whitespace_stripped(self):  # [D7]
        r = row(date=" 2026-09-01 ", host=" db-prod-01 ", used=" 740 ")
        result, warnings = self.run_row(r)
        self.assertEqual(result, ("db-prod-01", day("2026-09-01", 740.0, 1000.0, 62.0)))
        self.assertEqual(warnings, [])

    def test_04_bad_date_skipped_with_warning(self):  # [D7] strict YYYY-MM-DD only
        for bad in ["2026-13-01", "2026-02-30", "09/01/2026", "2026-9-1", "20260901", ""]:
            with self.subTest(date=bad):
                result, warnings = self.run_row(row(date=bad))
                self.assertIsNone(result)
                self.assertEqual(len(warnings), 1)

    def test_04b_warning_mentions_line_number(self):
        result, warnings = self.run_row(row(date="garbage"))
        self.assertIn("line 2", warnings[0])

    def test_05_impossible_sizes_skipped(self):  # [D7 impossible]
        cases = [row(used="-5"), row(total="0"), row(total="-1000"),
                 row(used=""), row(total="abc"), row(used="nan")]
        for r in cases:
            with self.subTest(row=r):
                result, warnings = self.run_row(r)
                self.assertIsNone(result)
                self.assertEqual(len(warnings), 1)

    def test_05b_zero_used_is_valid(self):
        result, warnings = self.run_row(row(used="0"))
        self.assertEqual(result[1].used_gb, 0.0)
        self.assertEqual(warnings, [])

    def test_06_used_over_total_kept_with_warning(self):  # [D7 doubtful]
        result, warnings = self.run_row(row(used="1100", total="1000"))
        self.assertEqual(result, ("db-prod-01", day("2026-09-01", 1100.0, 1000.0, 62.0)))
        self.assertEqual(len(warnings), 1)

    def test_07_bad_inode_row_kept_inode_none(self):  # [D7]
        for bad in ["", "abc", "101", "-1", "nan"]:
            with self.subTest(inode=bad):
                result, warnings = self.run_row(row(inode=bad))
                self.assertIsNotNone(result)
                self.assertIsNone(result[1].inode_pct)
                self.assertEqual(result[1].used_gb, 740.0)  # disk data still used
                self.assertEqual(len(warnings), 1)

    def test_07b_inode_boundaries_valid(self):
        for ok in ["0", "100", "99.9"]:
            with self.subTest(inode=ok):
                result, warnings = self.run_row(row(inode=ok))
                self.assertEqual(result[1].inode_pct, float(ok))
                self.assertEqual(warnings, [])

    def test_08_blank_host_skipped(self):  # [D7] can't attribute the row
        for bad in ["", "   "]:
            with self.subTest(host=repr(bad)):
                result, warnings = self.run_row(row(host=bad))
                self.assertIsNone(result)
                self.assertEqual(len(warnings), 1)


# ---------------------------------------------------------------- tests 9-14, 20
class TestParseUsage(unittest.TestCase):

    def test_09_rows_sorted_by_date_per_host(self):
        series, _ = parse(HEADER
                          + "2026-09-03,a,30,100,5\n"
                          + "2026-09-01,b,10,100,5\n"
                          + "2026-09-01,a,10,100,5\n"
                          + "2026-09-02,a,20,100,5\n")
        self.assertEqual([d.date.isoformat() for d in series["a"]],
                         ["2026-09-01", "2026-09-02", "2026-09-03"])
        self.assertEqual(len(series["b"]), 1)

    def test_10_reordered_and_extra_columns(self):  # [D7] read by header name
        series, warnings = parse("host,inode_pct,region,total_gb,date,used_gb\n"
                                 "a,62,eu,1000,2026-09-01,740\n")
        self.assertEqual(series, {"a": [day("2026-09-01", 740.0, 1000.0, 62.0)]})
        self.assertEqual(warnings, [])

    def test_11_missing_required_column_is_error(self):  # [D7] bad file -> exit 1
        with self.assertRaises(alerts.InputError):
            parse("date,host,used_gb,total_gb\n2026-09-01,a,740,1000\n")

    def test_12a_header_only_means_no_data(self):  # [D12]
        series, warnings = parse(HEADER)
        self.assertEqual(series, {})
        self.assertEqual(warnings, [])

    def test_12b_completely_empty_file_is_error(self):  # [D12]
        with self.assertRaises(alerts.InputError):
            parse("")

    def test_13_bom_before_header(self):  # [D7] Excel-saved CSV
        series, _ = parse("﻿" + HEADER + "2026-09-01,a,740,1000,62\n")
        self.assertIn("a", series)

    def test_14_short_row_skipped_not_crash(self):
        series, warnings = parse(HEADER
                                 + "2026-09-01,a,740,1000,62\n"
                                 + "2026-09-02,a,790\n")
        self.assertEqual(len(series["a"]), 1)
        self.assertEqual(len(warnings), 1)
        self.assertIn("line 3", warnings[0])

    def test_14b_blank_lines_ignored(self):
        series, warnings = parse(HEADER + "\n2026-09-01,a,740,1000,62\n\n")
        self.assertEqual(len(series["a"]), 1)
        self.assertEqual(warnings, [])

    def test_20_header_names_with_spaces(self):
        series, _ = parse("date, host , used_gb,total_gb ,inode_pct\n"
                          "2026-09-01,a,740,1000,62\n")
        self.assertIn("a", series)


# ---------------------------------------------------------------- tests 15-19 [D2]
class TestDedupe(unittest.TestCase):

    def run_dedupe(self, rows):
        warnings = []
        result = alerts.dedupe(rows, warnings.append)
        return result, warnings

    def test_15_identical_rows_one_kept_silently(self):
        d = day("2026-09-01", 740.0, 1000.0, 62.0)
        result, warnings = self.run_dedupe([("a", d), ("a", d)])
        self.assertEqual(result, {"a": [d]})
        self.assertEqual(warnings, [])

    def test_16_identical_after_parsing(self):  # 740 vs 740.0 are the same value
        series, warnings = parse(HEADER
                                 + "2026-09-01,a,740,1000,62\n"
                                 + "2026-09-01,a,740.0, 1000 ,62.0\n")
        self.assertEqual(len(series["a"]), 1)
        self.assertEqual(warnings, [])

    def test_17_conflict_drops_that_day_only(self):
        keep = day("2026-09-02", 790.0, 1000.0, 64.0)
        result, warnings = self.run_dedupe([
            ("a", keep),
            ("a", day("2026-09-03", 790.0, 1000.0, 66.0)),
            ("a", day("2026-09-03", 865.0, 1000.0, 66.0)),
        ])
        self.assertEqual(result, {"a": [keep]})
        self.assertEqual(len(warnings), 1)

    def test_18_three_rows_two_match_one_differs(self):
        a = day("2026-09-03", 790.0, 1000.0, 66.0)
        b = day("2026-09-03", 865.0, 1000.0, 66.0)
        result, warnings = self.run_dedupe([("a", a), ("a", a), ("a", b)])
        self.assertEqual(result.get("a", []), [])
        self.assertEqual(len(warnings), 1)  # one warning per conflicting host-day

    def test_19_same_date_different_hosts_not_duplicates(self):
        d1 = day("2026-09-01", 740.0, 1000.0, 62.0)
        d2 = day("2026-09-01", 310.0, 500.0, 78.5)
        result, warnings = self.run_dedupe([("a", d1), ("b", d2)])
        self.assertEqual(result, {"a": [d1], "b": [d2]})
        self.assertEqual(warnings, [])


# ---------------------------------------------------------------- tests 21-26: parsing fixes
class TestParsingFixes(unittest.TestCase):

    def test_21_long_row_skipped(self):  # unquoted "1,500" would shift every column
        series, warnings = parse(HEADER + "2026-09-01,a,1,500,1000,62\n")
        self.assertEqual(series, {})
        self.assertEqual(len(warnings), 1)

    def test_22_trailing_empty_field_ok(self):  # "...,62," from some exporters
        series, warnings = parse(HEADER + "2026-09-01,a,740,1000,62,\n")
        self.assertEqual(len(series["a"]), 1)
        self.assertEqual(warnings, [])

    def test_23_inode_only_conflict_keeps_day(self):  # [D13]
        series, warnings = parse(HEADER + "2026-09-01,a,740,1000,62\n"
                                          "2026-09-01,a,740,1000,63\n")
        self.assertEqual(series, {"a": [day("2026-09-01", 740.0, 1000.0, None)]})
        self.assertEqual(len(warnings), 1)

    def test_24_blank_vs_value_inode_keeps_day(self):  # [D13]
        series, warnings = parse(HEADER + "2026-09-01,a,740,1000,\n"
                                          "2026-09-01,a,740,1000,62\n")
        self.assertIsNone(series["a"][0].inode_pct)
        self.assertEqual(len(warnings), 2)  # bad inode (parse_row) + conflict (dedupe)


# ---------------------------------------------------------------- helpers for rule tests
def run_rules(csv_text, rules):
    """Whole pipeline on strings; returns (alert lines, warnings)."""
    warnings = []
    series = alerts.parse_usage(io.StringIO(csv_text), warnings.append)
    parsed = alerts.parse_rules(json_text(rules), warnings.append)
    lines = [alerts.format_alert(a) for a in alerts.evaluate_all(parsed, series, warnings.append)]
    return lines, warnings


def json_text(rules):
    import json
    return json.dumps(rules)


def csv_for(host, used, total=100, inode=None, start="2026-09-01", skip=()):
    """One row per day from `start`; `used` is a list. Days whose index is in
    `skip` are left out (a gap). inode defaults to 0."""
    d0 = datetime.date.fromisoformat(start)
    out = HEADER
    for i, u in enumerate(used):
        if i in skip:
            continue
        ino = 0 if inode is None else inode[i]
        out += f"{d0 + datetime.timedelta(days=i)},{host},{u},{total},{ino}\n"
    return out


def dates(lines):
    return [line.split()[0][5:] for line in lines]  # "09-03"


UTIL = {"id": "1", "host": "a", "type": "utilization_pct", "threshold_pct": 85, "hysteresis_pct": 3}
GROW = {"id": "2", "host": "a", "type": "daily_growth_gb", "min_delta_gb": 10, "streak_days": 2}
DTF = {"id": "3", "host": "a", "type": "days_to_full", "lookback_days": 2, "max_days_left": 5}
INODE = {"id": "4", "host": "a", "type": "inode_divergence", "min_gap_pct": 25}


# ---------------------------------------------------------------- tests 30-34: utilization_pct
class TestUtilization(unittest.TestCase):

    def test_30_fires_at_exact_threshold(self):
        lines, _ = run_rules(csv_for("a", [84, 85]), [UTIL])
        self.assertEqual(lines, ["2026-09-02 1 a utilization_pct >= 85%"])

    def test_31_no_refire_inside_hysteresis_band(self):  # 82 is not strictly below 85-3
        lines, _ = run_rules(csv_for("a", [86, 82, 86]), [UTIL])
        self.assertEqual(dates(lines), ["09-01"])

    def test_32_refires_after_strictly_below(self):
        lines, _ = run_rules(csv_for("a", [86, 81.9, 86]), [UTIL])
        self.assertEqual(dates(lines), ["09-01", "09-03"])

    def test_33_latch_survives_gap(self):  # [D5] value-based, a gap does not re-arm
        lines, _ = run_rules(csv_for("a", [86, 0, 86], skip={1}), [UTIL])
        self.assertEqual(dates(lines), ["09-01"])

    def test_34_used_over_total_counts_as_full(self):  # [D7 doubtful]
        lines, warnings = run_rules(csv_for("a", [110]), [UTIL])
        self.assertEqual(dates(lines), ["09-01"])
        self.assertEqual(len(warnings), 1)


# ---------------------------------------------------------------- tests 40-44: daily_growth_gb
class TestDailyGrowth(unittest.TestCase):

    def test_40_fires_when_streak_reaches_n(self):  # deltas +10, +10
        lines, _ = run_rules(csv_for("a", [0, 10, 20]), [GROW])
        self.assertEqual(lines, ["2026-09-03 2 a daily_growth_gb >= 10GB (2d)"])

    def test_41_once_per_run(self):  # [D6] a third qualifying day does not re-fire
        lines, _ = run_rules(csv_for("a", [0, 10, 20, 30, 40]), [GROW])
        self.assertEqual(dates(lines), ["09-03"])

    def test_42_small_delta_resets_then_refires(self):  # +10 +10 | +5 | +10 +10
        lines, _ = run_rules(csv_for("a", [0, 10, 20, 25, 35, 45]), [GROW])
        self.assertEqual(dates(lines), ["09-03", "09-06"])

    def test_43_gap_breaks_streak(self):  # [D1] 09-03 missing: 10 -> 30 is not a daily delta
        lines, _ = run_rules(csv_for("a", [0, 10, 20, 30], skip={2}), [GROW])
        self.assertEqual(lines, [])

    def test_44_first_day_has_no_delta(self):  # streak_days 1, single row
        rule = dict(GROW, streak_days=1)
        lines, _ = run_rules(csv_for("a", [50]), [rule])
        self.assertEqual(lines, [])


# ---------------------------------------------------------------- tests 50-54: days_to_full
class TestDaysToFull(unittest.TestCase):

    def test_50_silent_until_lookback_plus_one_days(self):  # [D4]
        lines, _ = run_rules(csv_for("a", [80, 95]), [DTF])  # 1 transition < lookback 2
        self.assertEqual(lines, [])

    def test_51_fires_on_first_day_condition_holds(self):
        # 09-03: avg (90-70)/2 = 10/day, 10 left -> 1 day <= 5
        lines, _ = run_rules(csv_for("a", [70, 80, 90]), [DTF])
        self.assertEqual(lines, ["2026-09-03 3 a days_to_full <= 5d (2d)"])

    def test_52_no_growth_never_fires(self):  # only when growth > 0
        lines, _ = run_rules(csv_for("a", [99, 99, 99, 98]), [DTF])
        self.assertEqual(lines, [])

    def test_53_once_per_episode_rearms_on_recovery(self):  # [D5]
        # 09-03 fires; 09-04/05 growth <= 0 re-arms; 09-06 avg (75-60)/2 = 7.5/day,
        # 25 left -> 3.3 days <= 5 -> fires again (09-07 is still true, no repeat)
        lines, _ = run_rules(csv_for("a", [70, 80, 90, 60, 60, 75, 95]), [DTF])
        self.assertEqual(dates(lines), ["09-03", "09-06"])

    def test_54_gap_resets_history(self):  # [D1, D4] after the gap needs 3 days again
        lines, _ = run_rules(csv_for("a", [70, 80, 0, 90, 95], skip={2}), [DTF])
        self.assertEqual(lines, [])


# ---------------------------------------------------------------- tests 60-63: inode_divergence
class TestInodeDivergence(unittest.TestCase):

    def test_60_fires_on_first_day_if_already_diverged(self):  # [D3] starts armed
        lines, _ = run_rules(csv_for("a", [50], inode=[75]), [INODE])
        self.assertEqual(lines, ["2026-09-01 4 a inode_divergence >= 25%"])

    def test_61_no_repeat_while_above(self):
        lines, _ = run_rules(csv_for("a", [50, 50, 50], inode=[80, 80, 80]), [INODE])
        self.assertEqual(dates(lines), ["09-01"])

    def test_62_refires_after_dropping_below(self):  # gaps 30, 24, 25
        lines, _ = run_rules(csv_for("a", [50, 50, 50], inode=[80, 74, 75]), [INODE])
        self.assertEqual(dates(lines), ["09-01", "09-03"])

    def test_63_unknown_inode_rearms(self):  # [D7] bad inode = not evaluable that day
        lines, _ = run_rules(csv_for("a", [50, 50, 50], inode=[80, "x", 80]), [INODE])
        self.assertEqual(dates(lines), ["09-01", "09-03"])


# ---------------------------------------------------------------- tests 70-76: rules file
class TestRules(unittest.TestCase):

    def rules(self, raw):
        warnings = []
        return alerts.parse_rules(json_text(raw), warnings.append), warnings

    def test_70_bad_type_values_skipped_not_crash(self):  # [D9] ["x"] is unhashable
        for t in [["x"], {"a": 1}, None, "disk_magic"]:
            with self.subTest(type=t):
                rules, warnings = self.rules([dict(UTIL, type=t)])
                self.assertEqual(rules, [])
                self.assertEqual(len(warnings), 1)

    def test_71_huge_or_odd_numbers_skipped(self):  # [D9]
        for v in [10 ** 400, True, "85", None]:
            with self.subTest(value=v):
                rules, warnings = self.rules([dict(UTIL, threshold_pct=v)])
                self.assertEqual(rules, [])

    def test_72_missing_hysteresis_defaults_to_zero(self):  # [D9]
        raw = {k: v for k, v in UTIL.items() if k != "hysteresis_pct"}
        rules, warnings = self.rules([raw])
        self.assertEqual(rules[0]["hysteresis_pct"], 0)
        self.assertEqual(len(warnings), 1)

    def test_73_streak_days_must_be_whole(self):
        ok, _ = self.rules([dict(GROW, streak_days=2.0)])
        self.assertEqual(ok[0]["streak_days"], 2)
        for bad in [1.5, 0, -1]:
            with self.subTest(streak_days=bad):
                rules, _ = self.rules([dict(GROW, streak_days=bad)])
                self.assertEqual(rules, [])

    def test_74_unknown_host_warns(self):  # [D9] probably a typo
        lines, warnings = run_rules(csv_for("a", [90]), [dict(UTIL, host="A")])
        self.assertEqual(lines, [])
        self.assertTrue(any("'A'" in w for w in warnings))

    def test_75_sort_numeric_ids_then_text(self):  # [D10]
        rules = [dict(UTIL, id="10"), dict(UTIL, id="2"), dict(UTIL, id="b")]
        lines, _ = run_rules(csv_for("a", [90]), rules)
        self.assertEqual([line.split()[1] for line in lines], ["2", "10", "b"])

    def test_76_number_format(self):  # [D11]
        self.assertEqual(alerts.fmt_num(85), "85")
        self.assertEqual(alerts.fmt_num(85.0), "85")
        self.assertEqual(alerts.fmt_num(85.5), "85.5")


# ---------------------------------------------------------------- tests 80-82: whole program
HERE = os.path.dirname(os.path.abspath(__file__))


class TestMain(unittest.TestCase):

    def run_main(self, csv_text, rules_text):
        with tempfile.TemporaryDirectory() as tmp:
            c, r = os.path.join(tmp, "u.csv"), os.path.join(tmp, "r.json")
            with open(c, "w", encoding="utf-8") as f:
                f.write(csv_text)
            with open(r, "w", encoding="utf-8") as f:
                f.write(rules_text)
            return alerts.main([c, r])

    def test_80_brief_sample_output(self):
        with open(os.path.join(HERE, "disk_usage.csv"), encoding="utf-8-sig") as f:
            series = alerts.parse_usage(f, lambda m: None)
        with open(os.path.join(HERE, "rules.json"), encoding="utf-8") as f:
            rules = alerts.parse_rules(f.read(), lambda m: None)
        lines = [alerts.format_alert(a) for a in alerts.evaluate_all(rules, series, lambda m: None)]
        self.assertEqual(lines, [
            "2026-09-03 1 db-prod-01 utilization_pct >= 85%",
            "2026-09-05 2 app-node-02 daily_growth_gb >= 40GB (2d)",
            "2026-09-06 3 db-prod-01 days_to_full <= 5d (4d)",
            "2026-09-08 4 app-node-02 inode_divergence >= 25%",
        ])

    def test_81_unclosed_quote_is_clean_error(self):  # csv.Error -> exit 1, no traceback
        big = HEADER + '2026-09-01,"a,1,100,5\n' + "2026-09-02,a,1,100,5\n" * 20000
        with contextlib_quiet():
            self.assertEqual(self.run_main(big, json_text([UTIL])), 1)

    def test_82_bad_json_is_clean_error(self):
        with contextlib_quiet():
            self.assertEqual(self.run_main(HEADER, "[{"), 1)


def contextlib_quiet():
    """Silence stderr from main() inside a test."""
    import contextlib
    return contextlib.redirect_stderr(io.StringIO())


if __name__ == "__main__":
    unittest.main()
