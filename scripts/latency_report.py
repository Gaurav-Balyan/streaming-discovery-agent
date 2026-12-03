"""
Phase 7d: numbers from Agent B's request log (logs/requests.jsonl, one JSON line per request).

    python scripts/latency_report.py                       # the whole log
    python scripts/latency_report.py --since 2026-12-02    # lines from this date (UTC) on
    python scripts/latency_report.py --file other.jsonl

Per operation: requests, error rate, outcomes/codes, p50 / p95 / max duration, and what the time went on
(catalog-mcp starts, tool calls, model calls). Percentiles of few requests are rough: say how many there were.
"""
import argparse
import json
import math
import sys
from collections import Counter, defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def percentile(values: list[float], p: float) -> float | None:
    """Nearest-rank percentile (no interpolation: with few values, an observed value is more honest)."""
    if not values:
        return None
    ordered = sorted(values)
    return ordered[max(0, math.ceil(p / 100 * len(ordered)) - 1)]


def read(path: Path, since: str | None) -> list[dict]:
    rows = []
    for n, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        if not line.strip():
            continue
        try:
            row = json.loads(line)
        except ValueError:
            print(f"(line {n} is not JSON: skipped)", file=sys.stderr)
            continue
        if since and row.get("ts", "") < since:
            continue
        rows.append(row)
    return rows


def ms(v) -> str:
    return "-" if v is None else (f"{v / 1000:.1f}s" if v >= 1000 else f"{v:.0f}ms")


def report(rows: list[dict]) -> str:
    out = []
    by_op = defaultdict(list)
    for r in rows:
        by_op[r.get("operation") or "(none)"].append(r)
    out.append(f"{len(rows)} request(s), {rows[0]['ts'] if rows else '-'} .. {rows[-1]['ts'] if rows else '-'}\n")
    out.append(f"{'operation':<16}{'n':>5}{'errors':>8}{'p50':>9}{'p95':>9}{'max':>9}   "
               f"{'catalog start p50':>18}{'started':>9}{'tools/req':>10}{'model/req':>10}")
    for op, rs in sorted(by_op.items()):
        durations = [r["duration_ms"] for r in rs if "duration_ms" in r]
        errors = sum(r.get("outcome") != "ok" for r in rs)
        starts = [r["catalog_start_ms"] / r["catalog_starts"] for r in rs if r.get("catalog_starts")]
        started = sum(bool(r.get("catalog_starts")) for r in rs) / len(rs)   # ADR-010: near 0% when warm
        tools = sum(r.get("tool_calls", 0) for r in rs) / len(rs)
        models = sum(r.get("model_calls", 0) for r in rs) / len(rs)
        out.append(f"{op:<16}{len(rs):>5}{f'{errors / len(rs):.0%}':>8}{ms(percentile(durations, 50)):>9}"
                   f"{ms(percentile(durations, 95)):>9}{ms(max(durations, default=None)):>9}   "
                   f"{ms(percentile(starts, 50)):>18}{f'{started:.0%}':>9}{tools:>10.1f}{models:>10.1f}")
    codes = Counter((r.get("operation"), r.get("outcome"), r.get("code")) for r in rows if r.get("outcome") != "ok")
    if codes:
        out.append("\nnot ok (operation, outcome, code): count")
        for (op, outcome, code), n in codes.most_common():
            out.append(f"  {op} {outcome} {code or ''}: {n}")
    restarts = sum(r.get("catalog_restarts", 0) for r in rows)
    if restarts:
        out.append(f"\ncatalog-mcp replaced {restarts:g} time(s) (died or stuck; ADR-010)")
    batch = [r for r in rows if "items" in r]
    if batch:
        items, errors = sum(r["items"] for r in batch), sum(r.get("errors", 0) for r in batch)
        out.append(f"\nbatches: {len(batch)}, {items} title(s), {errors} per-title error(s)")
    return "\n".join(out)


def main(argv=None) -> int:
    p = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    p.add_argument("--file", type=Path, default=ROOT / "logs" / "requests.jsonl")
    p.add_argument("--since", help="ISO date or time (UTC), e.g. 2026-12-02 or 2026-12-02T15:00")
    a = p.parse_args(argv)
    if not a.file.exists():
        print(f"No request log at {a.file}: start Agent B (python -m discovery_agent) and send it requests.")
        return 1
    rows = read(a.file, a.since)
    print(report(rows) if rows else "No requests in that range.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
