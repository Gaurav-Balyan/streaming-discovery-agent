"""
Phase 7: time budgets that NEST (budgets.py, config/budgets.json). Every inner limit is shorter than the
one around it, so the inner layer answers with a clean result instead of being cut off:
    provider request x attempts  <  tool timeout  <  operation budget  <  the caller's deadline (Agent A's test)
"""
import copy
import json

import pytest
from a2a.types import TaskState
from a2a_helpers import data, result_of, send, status_text

from discovery_agent import budgets, config, contract, tools


def shipped_tool_timeouts() -> dict:
    return {name: spec.timeout_s for name, spec in tools.tool_config().tools.items()}


def test_the_shipped_budgets_are_valid_and_nest():
    b = budgets.load()
    assert budgets.check(b, shipped_tool_timeouts()) == []
    assert config.OPERATION_BUDGET_S == b["operations"]
    assert config.CATALOG_RETRIES == b["provider"]["attempts"] and config.PROVIDER_TIMEOUT == b["provider"]["timeout_s"]


def test_a_provider_slower_than_the_tool_timeout_is_refused():
    b = copy.deepcopy(budgets.load())
    b["provider"]["timeout_s"] = 5                    # 5 x 2 + 0.5 = 10.5 s, the tool timeout is 9.5 s
    problems = budgets.check(b, shipped_tool_timeouts())
    assert problems and "search_title's timeout" in problems[0], problems


def test_a_tool_timeout_not_below_the_operation_budget_is_refused():
    b = budgets.load()
    problems = budgets.check(b, {"search_title": 9.5, "search_youtube": 10})   # 10 + 2 (close) == the 12 s budget
    assert any("search_youtube's timeout 10s + closing catalog-mcp 2s is not below the search_youtube budget" in p
               for p in problems), problems


def test_an_invalid_budgets_file_is_refused(tmp_path):
    raw = budgets.load()
    del raw["operations"]["discover"]
    path = tmp_path / "budgets.json"
    path.write_text(json.dumps(raw))
    with pytest.raises(budgets.BudgetError, match="discover"):
        budgets.load(path)


def test_the_mcp_read_timeout_is_only_a_backstop_above_the_tool_timeouts():
    assert config.CATALOG_CALL_TIMEOUT > max(shipped_tool_timeouts().values())


# ---------------------------------------------------------------- the budget in action (fake catalog, mode slow)
def ask(operation, **params):
    task = send(data({"contract": "discovery/1", "operation": operation, "request_id": "t-9#1", "params": params}))
    assert task.status.state == TaskState.TASK_STATE_COMPLETED, status_text(task)
    r = result_of(task)
    contract.validate_result(r)
    return r


def test_an_operation_over_its_budget_answers_deadline_itself(catalog_mode, monkeypatch):
    catalog_mode("slow")                                         # "Slow..." takes 3 s
    monkeypatch.setitem(config.OPERATION_BUDGET_S, "lookup_title", 1.0)
    r = ask("lookup_title", title="Slow Title")
    assert r["outcome"] == "provider_error" and r["error"]["code"] == "DEADLINE", r
    assert r["data"] is None


def test_a_batch_returns_what_it_found_and_marks_the_rest_deadline(catalog_mode, monkeypatch):
    catalog_mode("slow")
    monkeypatch.setenv("SLOW_S", "30")                              # "Slow..." takes 30 s
    monkeypatch.setitem(config.OPERATION_BUDGET_S, "lookup_titles", 10)    # 7 s for titles (3 s margin: close
    # the busy catalog-mcp + answer), incl. starting it (2-3 s on a busy machine): plenty for The Friend
    r = ask("lookup_titles", titles=[{"title": "The Friend", "year": "2025"}, {"title": "Slow Title"}])
    assert r["outcome"] == "ok", r
    friend, slow = r["data"]["items"]
    assert friend["status"] == "found" and friend["matches"][0]["ids"] == {"netflix": "82182295"}
    assert slow["status"] == "error" and slow["error"]["code"] == "DEADLINE", slow


def test_within_the_budget_nothing_changes(catalog_mode):
    catalog_mode("slow")
    r = ask("lookup_title", title="The Friend", year="2025")
    assert r["outcome"] == "ok" and r["data"]["matches"][0]["title"] == "The Friend"
