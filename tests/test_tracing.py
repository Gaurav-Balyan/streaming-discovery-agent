"""
Phase 7c: Agent B continues the CALLER's trace, and its spans say what happened, without secrets.

    Agent A's span --traceparent header--> a2a request (SERVER) > operation <op> > tool <name> > (MCP SDK client span)
    catalog-mcp runs in its own process: the MCP SDK carries the trace there in _meta (checked live in Jaeger).
"""
import os

import pytest
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

import tokens
from a2a_helpers import data, result_of, send

from discovery_agent import tracing

MEMORY = InMemorySpanExporter()
tracing.setup("test", extra_exporter=MEMORY)          # once per process: a global provider

CALLER_TRACE = "4bf92f3577b34da6a3ce929d0e0e4736"
CALLER_SPAN = "00f067aa0ba902b7"
TRACEPARENT = f"00-{CALLER_TRACE}-{CALLER_SPAN}-01"
GOOD = {"contract": "discovery/1", "operation": "lookup_title", "request_id": "t-7#1",
        "params": {"title": "The Friend", "year": "2025"}}


def spans_of(**kw):
    MEMORY.clear()
    try:
        task = send(data(GOOD), **kw)
    except Exception:  # noqa: BLE001   a refused request: the client raises on the 401
        task = None
    every = list(MEMORY.get_finished_spans())
    spans_of.every = every
    return task, [s for s in every if s.instrumentation_scope.name == "discovery_agent"]


def ancestors(span) -> list:
    """Every span above this one (any library's: the a2a SDK adds its own in between)."""
    ids = {s.context.span_id: s for s in spans_of.every}
    out, parent = [], span.parent
    while parent is not None and parent.span_id in ids:
        out.append(ids[parent.span_id])
        parent = ids[parent.span_id].parent
    return out


def by_name(spans, name):
    found = [s for s in spans if s.name == name]
    assert found, f"no span {name!r} in {[s.name for s in spans]}"
    return found[0]


def test_the_callers_trace_is_continued(catalog_mode):
    catalog_mode("ok")
    task, spans = spans_of(headers={"traceparent": TRACEPARENT})
    assert result_of(task)["outcome"] == "ok"
    request = by_name(spans, "a2a request")
    assert f"{request.context.trace_id:032x}" == CALLER_TRACE          # the same trace as Agent A's
    assert f"{request.parent.span_id:016x}" == CALLER_SPAN             # under Agent A's span
    assert request.attributes["trace.continued_from_caller"] is True
    assert all(f"{s.context.trace_id:032x}" == CALLER_TRACE for s in spans)


def test_the_spans_nest_and_say_what_happened(catalog_mode):
    catalog_mode("ok")
    _, spans = spans_of(headers={"traceparent": TRACEPARENT})
    request, op, tool = by_name(spans, "a2a request"), by_name(spans, "operation lookup_title"), by_name(spans, "tool search_title")
    assert request in ancestors(op) and op in ancestors(tool)
    assert request.attributes["auth.decision"] == "verified" and request.attributes["discovery.caller"] == "concierge-agent"
    assert op.attributes["discovery.request_id"] == "t-7#1" and op.attributes["discovery.outcome"] == "ok"
    assert op.attributes["discovery.budget_s"] == 12
    assert tool.attributes["tool.caller"] == "operation:lookup_title" and tool.attributes["tool.attempts"] == 1


def test_without_a_traceparent_agent_b_starts_its_own_trace(catalog_mode):
    catalog_mode("ok")
    _, spans = spans_of()
    request = by_name(spans, "a2a request")
    assert request.parent is None and request.attributes["trace.continued_from_caller"] is False


def test_a_failed_lookup_is_marked_on_the_operation_and_the_tool(catalog_mode):
    catalog_mode("rate_limited")
    _, spans = spans_of()
    op, tool = by_name(spans, "operation lookup_title"), by_name(spans, "tool search_title")
    assert op.attributes["discovery.outcome"] == "rate_limited" and op.attributes["discovery.error_code"] == "RATE_LIMITED"
    assert not op.status.is_ok and tool.attributes["tool.error_code"] == "RATE_LIMITED"


def test_a_refused_request_is_traced_with_the_reason():
    _, spans = spans_of(token=None)
    request = by_name(spans, "a2a request")
    assert request.attributes["auth.decision"] == "denied" and request.attributes["auth.code"] == "NO_TOKEN"
    assert request.attributes["http.response.status_code"] == 401 and not request.status.is_ok
    assert not [s for s in spans if s.name.startswith("operation")]


def test_no_token_and_no_question_text_in_any_span(catalog_mode):
    catalog_mode("ok")
    token = tokens.good()
    _, spans = spans_of(token=token)
    text = " ".join(str(dict(s.attributes or {})) for s in spans)
    assert token not in text and token[:20] not in text
    assert "The Friend" not in text                                   # content only with TRACE_CONTENT=1


# ---------------------------------------------------------------- Phase 8e: Application Insights
def test_azure_mode_builds_the_exporter_from_the_connection_string(monkeypatch):
    pytest.importorskip("azure.monitor.opentelemetry.exporter")
    monkeypatch.setenv("TRACING", "azure")
    monkeypatch.setenv("APPLICATIONINSIGHTS_CONNECTION_STRING",
                       "InstrumentationKey=00000000-0000-0000-0000-000000000000;"
                       "IngestionEndpoint=https://ingestion.example.invalid/")
    monkeypatch.delenv("APPLICATIONINSIGHTS_STATSBEAT_DISABLED_ALL", raising=False)
    exporter = tracing.azure_exporter()
    assert type(exporter).__name__ == "AzureMonitorTraceExporter"
    assert os.environ["APPLICATIONINSIGHTS_STATSBEAT_DISABLED_ALL"] == "true"     # no usage reports to Microsoft


def test_azure_mode_without_a_connection_string_exports_nothing(monkeypatch, capsys):
    monkeypatch.setenv("TRACING", "azure")
    monkeypatch.delenv("APPLICATIONINSIGHTS_CONNECTION_STRING", raising=False)
    monkeypatch.setattr(tracing, "_provider", None)
    assert tracing.setup("streaming-discovery-agent") is False
    assert "APPLICATIONINSIGHTS_CONNECTION_STRING is not set" in capsys.readouterr().err   # never stdout (MCP)
    assert tracing._provider is None
