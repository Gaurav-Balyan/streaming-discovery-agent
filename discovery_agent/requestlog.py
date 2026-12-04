"""
Phase 7d: ONE JSON line per A2A request that reached Agent B's executor, in logs/requests.jsonl.

    {"ts", "request_id", "trace_id", "caller", "operation", "outcome", "code", "duration_ms",
     "budget_s", "tool_calls", "model_calls", "skills", "catalog_starts", "catalog_start_ms", "items", "errors"}
    and "catalog_restarts" when the kept catalog-mcp (ADR-010) was replaced during the request.

Ids, codes, counts and times only: never a token, the question or a title. Refusals before the executor
(401/403/429 in the middleware) are in the audit log already (auth.audit), also one JSON line each.
scripts/latency_report.py reads this file. Phase 8 sends the same numbers as OpenTelemetry metrics.

The counters are per request (a contextvar), filled in where things happen: tools.ToolExecutor counts tool
calls and catalog-mcp starts, discover counts model calls and records the skills.
"""
import contextvars
import json
import logging
import time
from datetime import datetime, timezone

log = logging.getLogger("discovery_agent.requests")
_stats: contextvars.ContextVar[dict | None] = contextvars.ContextVar("request_stats", default=None)


def begin() -> dict:
    stats = {"tool_calls": 0, "model_calls": 0, "catalog_starts": 0, "catalog_start_ms": 0.0, "_t0": time.monotonic()}
    _stats.set(stats)
    return stats


def add(key: str, amount: float = 1) -> None:
    stats = _stats.get()
    if stats is not None:
        stats[key] = stats.get(key, 0) + amount


def note(**fields) -> None:
    stats = _stats.get()
    if stats is not None:
        stats.update(fields)


def write(stats: dict, **fields) -> dict:
    """Write the line for this request. fields: request_id, caller, operation, outcome, code, ..."""
    entry = {"ts": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")[:-4] + "Z",
             **{k: v for k, v in fields.items() if v is not None},
             "duration_ms": round((time.monotonic() - stats["_t0"]) * 1000),
             **{k: (round(v) if isinstance(v, float) else v) for k, v in stats.items()
                if not k.startswith("_") and v not in (None, [], "")}}
    log.info(json.dumps(entry, sort_keys=True))
    return entry


def to_file(path) -> None:
    """main(): append the lines to `path` (JSON Lines). Nothing else goes to this file.
    "-" = standard output (Phase 8b: in a container, where the platform collects stdout)."""
    import sys
    from pathlib import Path
    if str(path) == "-":
        handler = logging.StreamHandler(sys.stdout)
    else:
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        handler = logging.FileHandler(path, encoding="utf-8")
    handler.setFormatter(logging.Formatter("%(message)s"))
    log.addHandler(handler)
    log.setLevel(logging.INFO)
    log.propagate = False                      # the console keeps its short human line (server.py)
