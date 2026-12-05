"""
Agent B's OpenTelemetry tracing (Phase 7c): one trace from Agent A, through Agent B, to the catalog provider.

    Agent A  a2a discovery <op>   --HTTP, W3C traceparent header-->  Agent B  a2a request          (TraceMiddleware)
                                                                               operation <op>      (server.py)
                                                                                 tool <name>       (tools.py)
                                                                                   (MCP _meta: the SDK carries it)
                                                                     catalog-mcp   tools/call <name> (the MCP SDK)
                                                                                     catalog lookup / provider request

setup() installs an exporter only when TRACING names one: "jaeger" (OTLP over HTTP, OTLP_ENDPOINT, as in Agent A)
and/or "azure" (Phase 8e: Azure Monitor Application Insights, APPLICATIONINSIGHTS_CONNECTION_STRING; the exporter's
own usage reports to Microsoft, "statsbeat", are switched off). Without one every span is a cheap no-op. Never in a span: tokens; the question or results only with TRACE_CONTENT=1.
The OpenAI Agents SDK's own tracing stays OFF (runtime.py, ADR-003): it would send traces to OpenAI.
"""
import json
import os
from contextlib import contextmanager

from opentelemetry import context as otel_context
from opentelemetry import propagate, trace
from opentelemetry.trace import SpanKind, Status, StatusCode

tracer = trace.get_tracer("discovery_agent")
_provider = None


def modes() -> set[str]:
    return {m.strip() for m in os.environ.get("TRACING", "").split(",") if m.strip()}


def content_allowed() -> bool:
    return os.environ.get("TRACE_CONTENT", "").strip().lower() in ("1", "true", "yes", "on")


def setup(service_name: str, extra_exporter=None) -> bool:
    """Install the SDK (once per process). Returns True when spans are exported somewhere."""
    global _provider
    if _provider is not None:
        return True
    if not ({"jaeger", "azure"} & modes()) and extra_exporter is None:
        return False
    from opentelemetry.sdk.resources import Resource
    from opentelemetry.sdk.trace import TracerProvider
    from opentelemetry.sdk.trace.export import BatchSpanProcessor, SimpleSpanProcessor
    _provider = TracerProvider(resource=Resource.create({"service.name": service_name}))
    if "jaeger" in modes():
        from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
        endpoint = os.environ.get("OTLP_ENDPOINT", "http://localhost:4318").rstrip("/") + "/v1/traces"
        _provider.add_span_processor(BatchSpanProcessor(OTLPSpanExporter(endpoint=endpoint, timeout=3)))
    exporting = "jaeger" in modes()
    if "azure" in modes():
        exporter = azure_exporter()
        if exporter is not None:
            _provider.add_span_processor(BatchSpanProcessor(exporter))
            exporting = True
    if extra_exporter is not None:
        _provider.add_span_processor(SimpleSpanProcessor(extra_exporter))
        exporting = True
    if not exporting:                                  # TRACING=azure without a connection string: stay a no-op
        _provider = None
        return False
    trace.set_tracer_provider(_provider)
    return True


def azure_exporter():
    """Application Insights, or None (with a warning) when its connection string is missing."""
    conn = os.environ.get("APPLICATIONINSIGHTS_CONNECTION_STRING", "").strip()
    if not conn:
        import sys                                     # stderr: catalog-mcp's stdout is the MCP channel
        print("tracing: TRACING=azure but APPLICATIONINSIGHTS_CONNECTION_STRING is not set: no spans to Azure",
              file=sys.stderr, flush=True)
        return None
    os.environ.setdefault("APPLICATIONINSIGHTS_STATSBEAT_DISABLED_ALL", "true")   # no SDK usage reports
    from azure.monitor.opentelemetry.exporter import AzureMonitorTraceExporter
    return AzureMonitorTraceExporter(connection_string=conn)


def finish():
    if _provider is not None:
        _provider.force_flush()


@contextmanager
def span(name: str, attrs: dict | None = None, kind: SpanKind = SpanKind.INTERNAL):
    with tracer.start_as_current_span(name, kind=kind) as s:
        set_attrs(s, attrs or {})
        yield s


def set_attrs(s, attrs: dict):
    for key, value in attrs.items():
        if value is None:
            continue
        if isinstance(value, (dict, list, tuple)) and not (
                isinstance(value, (list, tuple)) and all(isinstance(v, str) for v in value)):
            value = json.dumps(value, sort_keys=True)[:500]
        s.set_attribute(key, value)


def set_current(attrs: dict):
    """Attributes on whatever span is open (e.g. the auth decision on the request span). Nothing when that
    span has already ended (a task can outlive the span it started under)."""
    s = trace.get_current_span()
    if s.is_recording():
        set_attrs(s, attrs)


def failed(s, description: str):
    s.set_status(Status(StatusCode.ERROR, description[:200]))


def trace_id() -> str | None:
    """The current trace id as hex (for log lines), or None outside a recorded trace."""
    ctx = trace.get_current_span().get_span_context()
    return f"{ctx.trace_id:032x}" if ctx.is_valid else None


class TraceMiddleware:
    """Pure ASGI middleware, OUTSIDE the auth middleware: continues the caller's trace (W3C traceparent) and
    opens the request span, so auth decisions, the operation, tool calls and catalog-mcp all land in it."""

    def __init__(self, app, traced_paths=("/",)):
        self.app, self.paths = app, set(traced_paths)

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http" or scope["method"] != "POST" or scope["path"] not in self.paths:
            return await self.app(scope, receive, send)
        carrier = {k.decode("latin-1"): v.decode("latin-1") for k, v in scope.get("headers") or []
                   if k in (b"traceparent", b"tracestate")}
        token = otel_context.attach(propagate.extract(carrier))
        status = {}

        async def send_and_note(message):
            if message["type"] == "http.response.start":
                status["code"] = message["status"]
            await send(message)
        try:
            with span("a2a request", {"http.request.method": "POST", "url.path": scope["path"],
                                      "trace.continued_from_caller": "traceparent" in carrier},
                      kind=SpanKind.SERVER) as s:
                await self.app(scope, receive, send_and_note)
                set_attrs(s, {"http.response.status_code": status.get("code")})
                if status.get("code", 200) >= 400:
                    failed(s, f"HTTP {status['code']}")
        finally:
            otel_context.detach(token)
