"""Parsing tests (1-20) for alerts.py.

Run from the project folder:  python -m unittest -v
Decision ids in brackets (D2, D7, ...) refer to the decisions log.
"""
import datetime
import io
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


if __name__ == "__main__":
    unittest.main()