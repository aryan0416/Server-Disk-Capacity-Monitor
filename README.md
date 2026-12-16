# Server Disk Capacity Monitor

Reads daily disk/inode snapshots (CSV), evaluates capacity rules (JSON), prints one line per alert.

## Run
Python 3.8+, standard library only, nothing to install.

    python alerts.py disk_usage.csv rules.json   # alerts -> stdout, warnings -> stderr
    python -m unittest -v                        # tests

Exit codes: 0 ok, 1 unusable input file, 2 wrong arguments. The brief's sample input stops at 09-03, so
`disk_usage.csv` here extends it (rows deliberately out of order) to reproduce the brief's four output lines exactly.

## Decisions (referenced as D1-D13 in the code)
Principle: compute only from data I have. **Impossible** values are discarded, **unresolvable** data is discarded,
**doubtful but possible** values are kept with a warning. A bad row or rule never stops the run; a bad file does.

| | Question | Choice |
|---|---|---|
| D1 | Missing calendar day | Breaks every day-to-day chain (streaks, lookback windows, "previous day"). |
| D2 | Duplicate host+date rows | Identical (after parsing, 740 = 740.0) collapse silently; conflicting ones drop that host-day, one warning. |
| D3 | inode_divergence with no previous day | Rules start armed: fires on day one or after a gap if the gap is already >= min. |
| D4 | days_to_full with short history | Needs lookback_days transitions over lookback_days+1 consecutive days; silent until then. |
| D5 | Re-arming | Every rule fires on the false -> true edge (shared `rising_edges`); a gap or "can't evaluate" re-arms. utilization_pct alone has hysteresis, and its latch survives gaps. |
| D6 | daily_growth_gb streak | Once per unbroken run; "active" means streak >= streak_days; delta == min counts; delta < min resets. |
| D7 | Bad CSV values | Bad date (strict YYYY-MM-DD), blank host, blank/NaN/inf/negative used, total <= 0: row skipped. Bad inode: unknown for the inode rule only. used > total: kept (disk is full). Columns found by header name; Excel BOM handled. |
| D8 | Disk resized | No special case: each day uses its own total, growth uses used_gb. |
| D9 | Bad rules | Unknown type, missing/invalid field, bool or NaN values: rule skipped. Missing hysteresis_pct = 0 (the one default). Same id, different rules: all run. |
| D10 | Output order | Date, then numeric ids numerically ("2" < "10"), other ids after as text; ties by host. |
| D11 | Number format | Shortest form: 85.0 -> "85", 85.5 -> "85.5". |
| D12 | Empty input | Header-only CSV: no alerts, exit 0. Completely empty file: error, exit 1. |
| D13 | Duplicates differing only in inode_pct | Keep the day, inode unknown, one warning (disk rules must still see it). |

## How I used the assistant
I used two Claude sessions. In a Claude Project set up as a mentor, I went through the brief: for each ambiguity it
gave options and trade-offs, and I chose. A second Claude chat reviewed those decisions and challenged several, then
wrote `alerts.py` and `test_alerts.py` from my decision log. I ran the tool and the tests, checked the output against
the brief's sample, and read the code until I could explain each function. Prompts in brief: "list the ambiguities
with options, I decide"; "try to break this decision"; "write the code and tests from my decisions"; "check it
against the sample output".

## What the assistant got wrong, and what I changed
- **inode_divergence on day one.** The first session recommended it never fire without a previous day, so a host
  already badly diverged would never alert. Caught in review; I chose "every rule starts armed" (D3).
- **Missing shared edge trigger.** The proposed design copied the false -> true logic into three rules, although D5
  says they share it. Caught in review; one `rising_edges()` helper instead.
- **Date parsing.** It said `date.fromisoformat` was enough and missed that Python 3.11+ also accepts `20260901`,
  so the tool could behave differently on another laptop. Found by a parsing test; added a strict YYYY-MM-DD check.
- **A wrong prediction.** For one days_to_full check the assistant predicted day 10; the tool gave day 11, and
  working it by hand showed the code was right. That is why I verify by running, not by trusting.

## Known limitations
days_to_full and inode_divergence have no hysteresis, so a value hovering at the threshold can re-fire. "First day"
in days_to_full could also be read as once ever; I chose once per episode (D5). Host names match exactly; a rule for
an unknown host gets a warning.