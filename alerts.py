
import csv
import datetime
import json
import math
import sys
from dataclasses import dataclass
from typing import Callable, Dict, Iterable, List, Optional, Tuple

REQUIRED_COLUMNS = ["date", "host", "used_gb", "total_gb", "inode_pct"]
EPS = 1e-9  # tolerance for float comparisons (e.g. 80.1 - 55.1 must count as 25)


# ============================================================ data
@dataclass(frozen=True)
class Day:
    date: datetime.date
    used_gb: float
    total_gb: float
    inode_pct: Optional[float]  # None = unknown (D7)


@dataclass(frozen=True)
class Alert:
    date: datetime.date
    rule_id: str
    host: str
    description: str


class InputError(Exception):
    """A whole input file is unusable -> main exits 1."""


Warn = Callable[[str], None]


# ============================================================ CSV parsing
def parse_number(text: Optional[str]) -> Optional[float]:
    """Float from text, or None for blank / non-numeric / NaN / inf (D7)."""
    if text is None:
        return None
    try:
        x = float(text.strip())
    except ValueError:
        return None
    return x if math.isfinite(x) else None


def parse_date(text: Optional[str]) -> Optional[datetime.date]:
    """Strict YYYY-MM-DD only (D7). Checked by hand first because
    date.fromisoformat also accepts '20260901' on Python 3.11+."""
    s = (text or "").strip()
    if len(s) != 10 or s[4] != "-" or s[7] != "-":
        return None
    digits = s[:4] + s[5:7] + s[8:]
    if not (digits.isascii() and digits.isdigit()):
        return None
    try:
        return datetime.date.fromisoformat(s)
    except ValueError:  # e.g. 2026-13-01, 2026-02-30
        return None


def parse_row(row: Dict[str, str], line_no: int, warn: Warn) -> Optional[Tuple[str, Day]]:
    """One CSV row -> (host, Day), or None if the row is unusable (D7)."""
    where = f"line {line_no}"
    host = (row.get("host") or "").strip()
    if not host:
        warn(f"{where}: blank host, row skipped")
        return None
    date = parse_date(row.get("date"))
    if date is None:
        warn(f"{where}: bad date {row.get('date')!r}, row skipped")
        return None
    used = parse_number(row.get("used_gb"))
    if used is None or used < 0:
        warn(f"{where}: bad used_gb {row.get('used_gb')!r}, row skipped")
        return None
    total = parse_number(row.get("total_gb"))
    if total is None or total <= 0:
        warn(f"{where}: bad total_gb {row.get('total_gb')!r}, row skipped")
        return None
    inode = parse_number(row.get("inode_pct"))
    if inode is None or not 0 <= inode <= 100:
        # impossible inode -> unknown for the inode rule only; disk rules still use the row
        warn(f"{where}: bad inode_pct {row.get('inode_pct')!r}, inode treated as unknown")
        inode = None
    if used > total:
        # doubtful but interpretable (disk is full) -> keep with a warning
        warn(f"{where}: used_gb {used:g} > total_gb {total:g}, kept")
    return host, Day(date, used, total, inode)


def dedupe(rows: List[Tuple[str, Day]], warn: Warn) -> Dict[str, List[Day]]:
    """D2: identical duplicates collapse silently; a host-day whose rows disagree
    on used_gb/total_gb is dropped (one warning). D13: rows that disagree only on
    inode_pct keep the day with inode unknown. Returns each host's days sorted by date."""
    by_key: Dict[Tuple[str, datetime.date], set] = {}
    for host, day in rows:
        by_key.setdefault((host, day.date), set()).add(day)  # Day is hashable (frozen)
    series: Dict[str, List[Day]] = {}
    for (host, date), versions in by_key.items():
        day = next(iter(versions))
        if len(versions) > 1:
            if len({(d.used_gb, d.total_gb) for d in versions}) > 1:
                warn(f"{host} {date.isoformat()}: {len(versions)} conflicting rows, day dropped")
                continue
            warn(f"{host} {date.isoformat()}: conflicting inode_pct, inode treated as unknown")
            day = Day(date, day.used_gb, day.total_gb, None)
        series.setdefault(host, []).append(day)
    for days in series.values():
        days.sort(key=lambda d: d.date)
    return series


def parse_usage(lines: Iterable[str], warn: Warn) -> Dict[str, List[Day]]:
    """CSV text lines -> {host: [Day sorted by date]}. Columns found by header name."""
    reader = csv.reader(lines)
    header = next(reader, None)
    if header is None:
        raise InputError("disk usage file is empty (no header)")
    names = [h.lstrip("﻿").strip() for h in header]  # BOM + spaces in header
    missing = [c for c in REQUIRED_COLUMNS if c not in names]
    if missing:
        raise InputError(f"disk usage file is missing column(s): {', '.join(missing)}")
    rows = []
    for fields in reader:
        if not any(f.strip() for f in fields):  # blank line
            continue
        extra = fields[len(names):]  # trailing empty fields (e.g. "...,62,") are harmless
        if len(fields) < len(names) or any(f.strip() for f in extra):  # "1,500" unquoted shifts columns
            warn(f"line {reader.line_num}: expected {len(names)} fields, got {len(fields)}, row skipped")
            continue
        parsed = parse_row(dict(zip(names, fields)), reader.line_num, warn)
        if parsed:
            rows.append(parsed)
    return dedupe(rows, warn)


# ============================================================ rules parsing
RULE_PARAMS = {  # type -> {param: kind}; "int" = whole number >= 1
    "utilization_pct": {"threshold_pct": "num", "hysteresis_pct": "num"},
    "daily_growth_gb": {"min_delta_gb": "num", "streak_days": "int"},
    "days_to_full": {"lookback_days": "int", "max_days_left": "num"},
    "inode_divergence": {"min_gap_pct": "num"},
}


def is_number(x: object) -> bool:
    # bool is a subclass of int in Python, so exclude it explicitly (D9)
    if not isinstance(x, (int, float)) or isinstance(x, bool):
        return False
    try:
        return math.isfinite(x)
    except OverflowError:  # JSON ints have no size limit: 10**400 can't become a float
        return False


def validate_rule(raw: object, index: int, warn: Warn) -> Optional[dict]:
    """One JSON rule -> normalised dict, or None (with a warning) if unusable (D9, D10)."""
    where = f"rule #{index + 1}"
    if not isinstance(raw, dict):
        warn(f"{where}: not a JSON object, skipped")
        return None

    rid = raw.get("id")
    if isinstance(rid, str) and rid.strip():
        rid = rid.strip()
    elif isinstance(rid, int) and not isinstance(rid, bool):
        rid = str(rid)
    else:
        warn(f"{where}: missing or invalid id {rid!r}, skipped")
        return None
    where = f"rule {rid}"

    host = raw.get("host")
    if not isinstance(host, str) or not host.strip():
        warn(f"{where}: missing or invalid host, skipped")
        return None
    rtype = raw.get("type")
    if not isinstance(rtype, str) or rtype not in RULE_PARAMS:  # a list/dict type would crash the dict lookup
        warn(f"{where}: unknown type {rtype!r}, skipped")
        return None

    rule = {"id": rid, "host": host.strip(), "type": rtype}
    for name, kind in RULE_PARAMS[rtype].items():
        value = raw.get(name)
        if value is None and name == "hysteresis_pct":
            warn(f"{where}: hysteresis_pct missing, using 0")  # the one documented default (D9)
            value = 0
        if not is_number(value):
            warn(f"{where}: {name} missing or not a number ({value!r}), skipped")
            return None
        if kind == "int":
            if value != int(value) or value < 1:
                warn(f"{where}: {name} must be a whole number >= 1 ({value!r}), skipped")
                return None
            value = int(value)
        if name == "hysteresis_pct" and value < 0:
            warn(f"{where}: hysteresis_pct is negative, skipped")
            return None
        rule[name] = value
    return rule


def parse_rules(text: str, warn: Warn) -> List[dict]:
    """Rules JSON text -> list of valid rules. A bad file raises InputError (D9)."""
    try:
        data = json.loads(text)
    except ValueError as e:
        raise InputError(f"rules file is not valid JSON: {e}")
    if not isinstance(data, list):
        raise InputError("rules file must contain a JSON list of rules")
    rules: List[dict] = []
    for i, raw in enumerate(data):
        rule = validate_rule(raw, i, warn)
        if rule is None:
            continue
        if rule in rules:  # exact duplicate -> drop silently
            continue
        if any(r["id"] == rule["id"] for r in rules):
            warn(f"rule {rule['id']}: id used by more than one rule, running all of them")
        rules.append(rule)
    return rules


# ============================================================ helpers
def utilization_pct(day: Day) -> float:
    return day.used_gb * 100 / day.total_gb  # *100 first: fewer float artefacts


def is_next_day(prev: Day, cur: Day) -> bool:
    """D1: 'daily'/'consecutive'/'previous day' mean calendar days."""
    return (cur.date - prev.date).days == 1


def rising_edges(conds: List[Optional[bool]]) -> List[int]:
    """D5: indices where cond is True and the previous entry is not True.
    None = not evaluable; it counts as 'not true', so the rule re-arms.
    Index 0 being True fires (rules start armed, D3)."""
    fired = []
    prev: Optional[bool] = None
    for i, cond in enumerate(conds):
        if cond is True and prev is not True:
            fired.append(i)
        prev = cond
    return fired


def edge_dates(days: List[Day], conds: List[Optional[bool]]) -> List[datetime.date]:
    """rising_edges over a host's days, with a missing calendar day inserted as
    None so a gap re-arms the rule (D1, D3)."""
    seq: List[Optional[bool]] = []
    dates: List[Optional[datetime.date]] = []
    for i, (day, cond) in enumerate(zip(days, conds)):
        if i > 0 and not is_next_day(days[i - 1], day):
            seq.append(None)
            dates.append(None)
        seq.append(cond)
        dates.append(day.date)
    return [dates[i] for i in rising_edges(seq)]


# ============================================================ evaluators
# Each takes one host's days (sorted by date) and returns the dates it fires on.
def eval_utilization(rule: dict, days: List[Day]) -> List[datetime.date]:
    """Fires at >= threshold; re-arms only when strictly below threshold - hysteresis.
    Value-based latch, so it persists across gaps (D3)."""
    threshold, rearm_below = rule["threshold_pct"], rule["threshold_pct"] - rule["hysteresis_pct"]
    fired, armed = [], True
    for day in days:
        u = utilization_pct(day)
        if armed and u >= threshold - EPS:
            fired.append(day.date)
            armed = False
        elif not armed and u < rearm_below - EPS:
            armed = True
    return fired


def eval_daily_growth(rule: dict, days: List[Day]) -> List[datetime.date]:
    """Streak of consecutive days with delta >= min_delta_gb; fires once per run
    when the streak reaches streak_days (D6). A gap or first day has no delta."""
    min_delta, need = rule["min_delta_gb"], rule["streak_days"]
    conds: List[Optional[bool]] = []
    streak = 0
    for i, day in enumerate(days):
        if i == 0 or not is_next_day(days[i - 1], day):
            streak = 0
        elif day.used_gb - days[i - 1].used_gb >= min_delta - EPS:
            streak += 1
        else:
            streak = 0
        conds.append(streak >= need)
    return edge_dates(days, conds)


def eval_days_to_full(rule: dict, days: List[Day]) -> List[datetime.date]:
    """Average growth over the last lookback_days consecutive transitions;
    not evaluable until that much history exists (D4). Edge-triggered (D5)."""
    lookback, max_left = rule["lookback_days"], rule["max_days_left"]
    conds: List[Optional[bool]] = []
    run = 0  # consecutive transitions ending at this day
    for i, day in enumerate(days):
        run = run + 1 if i > 0 and is_next_day(days[i - 1], day) else 0
        if run < lookback:
            conds.append(None)
            continue
        growth = (day.used_gb - days[i - lookback].used_gb) / lookback
        if growth <= 0:
            conds.append(False)
            continue
        days_left = (day.total_gb - day.used_gb) / growth  # negative if used > total (D7)
        conds.append(days_left <= max_left + EPS)
    return edge_dates(days, conds)


def eval_inode_divergence(rule: dict, days: List[Day]) -> List[datetime.date]:
    """(inode_pct - disk util%) >= min_gap_pct, edge-triggered (D3).
    Unknown inode (D7) -> not evaluable that day."""
    gap = rule["min_gap_pct"]
    conds: List[Optional[bool]] = [
        None if d.inode_pct is None else d.inode_pct - utilization_pct(d) >= gap - EPS
        for d in days
    ]
    return edge_dates(days, conds)


EVALUATORS: Dict[str, Callable[[dict, List[Day]], List[datetime.date]]] = {
    "utilization_pct": eval_utilization,
    "daily_growth_gb": eval_daily_growth,
    "days_to_full": eval_days_to_full,
    "inode_divergence": eval_inode_divergence,
}


# ============================================================ output
def fmt_num(x: float) -> str:
    """D11: 85 and 85.0 -> '85', 85.5 -> '85.5'."""
    if isinstance(x, float) and x.is_integer():
        return str(int(x))
    return str(x)


def describe(rule: dict) -> str:
    t = rule["type"]
    if t == "utilization_pct":
        return f"utilization_pct >= {fmt_num(rule['threshold_pct'])}%"
    if t == "daily_growth_gb":
        return f"daily_growth_gb >= {fmt_num(rule['min_delta_gb'])}GB ({rule['streak_days']}d)"
    if t == "days_to_full":
        return f"days_to_full <= {fmt_num(rule['max_days_left'])}d ({rule['lookback_days']}d)"
    return f"inode_divergence >= {fmt_num(rule['min_gap_pct'])}%"


def evaluate_all(rules: List[dict], series: Dict[str, List[Day]], warn: Warn) -> List[Alert]:
    alerts: List[Alert] = []
    for rule in rules:
        days = series.get(rule["host"])
        if not days:
            warn(f"rule {rule['id']}: no usable rows for host {rule['host']!r} in disk usage data")
            continue
        description = describe(rule)
        for date in EVALUATORS[rule["type"]](rule, days):
            alerts.append(Alert(date, rule["id"], rule["host"], description))
    return sorted(alerts, key=sort_key)


def sort_key(alert: Alert) -> tuple:
    """D10: date, then numeric ids ('2' < '10'), then other ids as text;
    ties broken by raw id, host, description so output is deterministic."""
    rid = alert.rule_id
    if rid.isascii() and rid.isdigit():
        return (alert.date, 0, int(rid), rid, alert.host, alert.description)
    return (alert.date, 1, 0, rid, alert.host, alert.description)


def format_alert(alert: Alert) -> str:
    return f"{alert.date.isoformat()} {alert.rule_id} {alert.host} {alert.description}"


def main(argv: List[str]) -> int:
    if len(argv) != 2:
        print("usage: python alerts.py disk_usage.csv rules.json", file=sys.stderr)
        return 2

    def warn(message: str) -> None:
        print(f"warning: {message}", file=sys.stderr)

    usage_path, rules_path = argv
    try:
        with open(rules_path, encoding="utf-8-sig") as f:
            rules = parse_rules(f.read(), warn)
        with open(usage_path, encoding="utf-8-sig", newline="") as f:
            series = parse_usage(f, warn)
    except (OSError, UnicodeDecodeError, csv.Error, InputError) as e:  # csv.Error: e.g. unclosed quote
        print(f"error: {e}", file=sys.stderr)
        return 1

    for alert in evaluate_all(rules, series, warn):
        print(format_alert(alert))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
