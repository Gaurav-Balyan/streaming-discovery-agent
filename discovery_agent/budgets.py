"""
Phase 7: Agent B's time budgets, from config/budgets.json (schema: schemas/budgets.schema.json).

Every inner limit is shorter than the one around it, so the inner layer ANSWERS (a clean rate_limited /
provider_error result) instead of being cut off by the outer one:

    provider request x attempts (+ backoff)  <  tool timeout (mcp_tools.json)
    tool timeout + close_s                   <  operation budget  <  caller deadline
    (close_s: an abandoned call leaves catalog-mcp busy; closing it takes up to ~2 s, measured in Phase 7d)

check() proves the first two '<' at startup (the server refuses to start otherwise, like an invalid
mcp_tools.json). The last '<' is the CALLER's side: Agent A has a test that reads this file.
When an operation runs out of its budget, server.py returns outcome provider_error, code DEADLINE.
"""
import json
import math
from pathlib import Path

from jsonschema import Draft202012Validator

BASE_DIR = Path(__file__).resolve().parent.parent
BUDGETS_FILE = BASE_DIR / "config" / "budgets.json"
SCHEMA = json.loads((BASE_DIR / "schemas" / "budgets.schema.json").read_text(encoding="utf-8"))

# Which tools each operation calls (one tool call at a time per title: lookup_titles runs them in waves).
OPERATION_TOOLS = {"lookup_title": ["search_title"], "lookup_titles": ["search_title"],
                   "search_youtube": ["search_youtube"], "discover": ["search_title", "search_youtube"]}


class BudgetError(ValueError):
    pass


def load(path: Path | None = None) -> dict:
    """The budgets, validated against the schema. Raises BudgetError (the server then refuses to start)."""
    path = path or BUDGETS_FILE
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as e:
        raise BudgetError(f"{path.name}: {e}") from None
    problems = sorted(Draft202012Validator(SCHEMA).iter_errors(raw), key=lambda e: list(e.absolute_path))
    if problems:
        where = ".".join(str(p) for p in problems[0].absolute_path) or "(top level)"
        raise BudgetError(f"{path.name}: {where}: {problems[0].message}")
    return raw


def provider_worst_case_s(b: dict) -> float:
    """The longest one catalog lookup can take inside catalog-mcp: every attempt times out, with backoff
    between attempts (resilience.retry_async: the delay doubles, at most base * 2**(n-1) each)."""
    p = b["provider"]
    backoff = sum(p["backoff_s"] * 2 ** i for i in range(p["attempts"] - 1))
    return p["timeout_s"] * p["attempts"] + backoff


def check(b: dict, tool_timeouts: dict[str, float]) -> list[str]:
    """Problems with the nesting (empty = fine). tool_timeouts: tool name -> timeout_s from mcp_tools.json."""
    problems = []
    worst = provider_worst_case_s(b)
    for tool, t in sorted(tool_timeouts.items()):
        if tool == "search_title" and not worst < t:
            problems.append(f"provider worst case {worst:g}s (timeout x attempts + backoff) is not below "
                            f"{tool}'s timeout {t:g}s")
    close = b["close_s"]
    for op, budget in sorted(b["operations"].items()):
        for tool in OPERATION_TOOLS[op]:
            if tool in tool_timeouts and not tool_timeouts[tool] + close < budget:
                problems.append(f"{tool}'s timeout {tool_timeouts[tool]:g}s + closing catalog-mcp {close:g}s is not "
                                f"below the {op} budget {budget:g}s")
    return problems


def mcp_read_timeout_s(tool_timeouts: dict[str, float]) -> int:
    """catalog-mcp's protocol read timeout: a backstop just above the longest tool timeout."""
    return math.ceil(max(tool_timeouts.values(), default=10)) + 1
