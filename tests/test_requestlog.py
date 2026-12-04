"""
Phase 7d: one JSON line per request (requestlog.py): ids, codes, counts and times; never a token or the question.
"""
import json
import logging

import pytest
from a2a_helpers import data, send
from test_discover import ask as ask_discover
from test_discover import model  # noqa: F401  (the scripted-model fixture)

REQ = {"contract": "discovery/1", "request_id": "t-5#1"}


@pytest.fixture
def lines(caplog):
    caplog.set_level(logging.INFO, logger="discovery_agent.requests")

    def read():
        return [json.loads(r.getMessage()) for r in caplog.records if r.name == "discovery_agent.requests"]
    return read


def test_a_lookup_is_one_line_with_its_numbers(catalog_mode, lines):
    catalog_mode("ok")
    send(data({**REQ, "operation": "lookup_title", "params": {"title": "The Friend", "year": "2025"}}))
    (line,) = lines()
    assert line["request_id"] == "t-5#1" and line["operation"] == "lookup_title" and line["caller"] == "concierge-agent"
    assert line["outcome"] == "ok" and "code" not in line and line["budget_s"] == 12
    assert line["tool_calls"] == 1 and line["catalog_starts"] == 1 and line["catalog_start_ms"] >= 0
    assert line["duration_ms"] >= line["catalog_start_ms"] and line["ts"].endswith("Z")


def test_a_failure_carries_its_code(catalog_mode, lines):
    catalog_mode("rate_limited")
    send(data({**REQ, "operation": "lookup_title", "params": {"title": "The Friend"}}))
    (line,) = lines()
    assert line["outcome"] == "rate_limited" and line["code"] == "RATE_LIMITED"


def test_a_batch_says_how_many_titles_and_errors(catalog_mode, lines):
    catalog_mode("ok")
    send(data({**REQ, "operation": "lookup_titles", "params": {"titles": [{"title": "The Friend"}, {"title": "zzzxqq"}]}}))
    (line,) = lines()
    assert line["items"] == 2 and line["errors"] == 0 and line["tool_calls"] == 2 and line["catalog_starts"] == 1


def test_a_rejected_request_is_a_line_too(lines):
    send(data({**REQ, "contract": "discovery/2", "operation": "lookup_title", "params": {"title": "x"}}))
    (line,) = lines()
    assert line["outcome"] == "rejected" and line["code"] == "UNSUPPORTED_CONTRACT"


def test_discover_counts_model_and_tool_calls_and_names_the_skills(model, lines):  # noqa: F811
    model([("search_title", {"title": "The Friend"})], "The Friend (2025) is on Netflix.")
    ask_discover("Where is The Friend streaming?")
    (line,) = lines()
    assert line["operation"] == "discover" and line["outcome"] == "ok"
    assert line["model_calls"] == 2 and line["tool_calls"] == 1 and line["skills"] == ["title-discovery"]
    assert "Friend" not in json.dumps(line)                     # never the question or a title


# ---------------------------------------------------------------- the report
def test_the_report_reads_the_lines(tmp_path):
    import importlib.util
    from pathlib import Path
    spec = importlib.util.spec_from_file_location("latency_report",
                                                  Path(__file__).resolve().parent.parent / "scripts" / "latency_report.py")
    lr = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(lr)
    rows = [{"ts": f"2026-12-02T10:00:0{i}Z", "operation": "lookup_title", "outcome": "ok", "duration_ms": d,
             "tool_calls": 1, "catalog_starts": 1, "catalog_start_ms": 1500} for i, d in enumerate([100, 200, 300, 4000])]
    rows.append({"ts": "2026-12-02T10:00:09Z", "operation": "lookup_title", "outcome": "rate_limited",
                 "code": "RATE_LIMITED", "duration_ms": 50, "tool_calls": 1})
    path = tmp_path / "r.jsonl"
    path.write_text("\n".join(json.dumps(r) for r in rows) + "\nnot json\n")
    assert lr.percentile([100, 200, 300, 4000, 50], 50) == 200 and lr.percentile([100, 200, 300, 4000, 50], 95) == 4000
    text = lr.report(lr.read(path, None))
    assert "lookup_title" in text and "20%" in text and "4.0s" in text and "1.5s" in text
    assert "lookup_title rate_limited RATE_LIMITED: 1" in text
    assert lr.read(path, "2026-12-02T10:00:05") == rows[-1:]


def test_dash_sends_the_lines_to_standard_output(capsys):
    import logging
    from discovery_agent import requestlog
    before = list(requestlog.log.handlers)
    try:
        requestlog.to_file("-")
        requestlog.write(requestlog.begin(), request_id="r-1", operation="lookup_title", outcome="ok")
        out = capsys.readouterr().out
    finally:
        for h in requestlog.log.handlers[len(before):]:
            requestlog.log.removeHandler(h)
        requestlog.log.propagate = True
    assert '"request_id": "r-1"' in out
