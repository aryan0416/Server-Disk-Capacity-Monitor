# Server Disk Capacity Monitor

Reads daily disk/inode snapshots (CSV), evaluates capacity rules (JSON), prints one line per alert.

## Run
Python 3.8+, standard library only, nothing to install.

    python alerts.py disk_usage.csv rules.json   # alerts -> stdout, warnings -> stderr
    python -m unittest -v                        # tests

Exit codes: 0 ok, 1 unusable input file, 2 wrong arguments. Output is sorted by date, then rule id
(numeric ids numerically, so "2" < "10"; other ids after, as text).

## How it treats data
1. **Impossible values are discarded.** Bad date (strict YYYY-MM-DD), blank host, blank/non-numeric/NaN/negative
   used_gb, total_gb <= 0: row skipped with a warning. A bad inode_pct only makes inode unknown that day.
2. **Unresolvable data is discarded.** Identical duplicate host+date rows collapse silently; conflicting ones drop that host-day with a warning.
3. **Doubtful but possible data is kept with a warning** (used_gb > total_gb = disk full).
4. **A missing calendar day breaks every chain:** streaks, lookback windows and "previous day" restart after it.
5. **Rules start armed and fire on the false -> true edge.** History rules stay silent until they have enough consecutive days.
6. **Only utilization_pct has hysteresis.** Missing hysteresis_pct is the one default (0, with a warning).
7. **A bad row or rule never stops the run; a bad file does** (missing, not JSON/not a list, missing CSV column).

Key choices: days_to_full needs lookback_days+1 consecutive days and re-arms when the condition goes false or after a gap;
daily_growth_gb fires once per unbroken run when it reaches streak_days (delta == min counts); a resized disk needs no
special case. Numbers print in shortest form (85.0 -> "85").

## How I used the assistant
I used Claude as a mentor, not a code generator. Prompts in brief: "explain the logic and edge cases first, I write
the code"; "give me options with trade-offs for each ambiguity, I decide"; "design the tests before each rule";
"review my code and try to break it: exact line, input, expected output"; "quiz me after each rule". I wrote the
code and tests; the assistant drafted this README from my decisions log, and I edited it.

## What the assistant got wrong, and what I changed
- **Missing shared edge-trigger.** Its proposed structure would have copied the same "fire on false -> true" logic
  into three rules. I spotted it while reviewing the function signatures and added one helper, `rising_edges()`,
  where None (gap / can't evaluate) re-arms the rule.
- **Date parsing.** It told me to "just test" `date.fromisoformat` and missed that Python 3.11+ also accepts `20260901`,
  so results could differ between my laptop and yours. I found it while writing parsing test 4 and added a strict
  YYYY-MM-DD check before parsing, plus a test.

Known limitation: days_to_full and inode_divergence have no hysteresis, so a value hovering at the threshold can re-fire.
