"""
Run ONE discover request inside this process, the way the server would, and record everything a check needs.

    the model       real Groq (runtime.model) or, for the self-test, a scripted one
    the catalog     tests/fake_catalog_server.py <mode>: fixed titles and videos, no RapidAPI, no YouTube
    recorded        the route (skills, tools offered), every tool call with its arguments and what it returned,
                    the result envelope, the answer text, model calls and tokens, time
"""
import _paths  # noqa: F401  (must come first)

import os
import sys
import tempfile
import time
from contextlib import contextmanager

from discovery_agent import config, contract, discover, requestlog, runtime, tools

FAKE_CATALOG = _paths.ROOT / "tests" / "fake_catalog_server.py"


@contextmanager
def fake_world(catalog_mode: str):
    """Agent B with the fake catalog in `catalog_mode`, its own temp state, and every tool call recorded."""
    saved_cmd, saved_call = config.CATALOG_MCP_COMMAND, tools.ToolExecutor.call
    saved_env = {k: os.environ.get(k) for k in ("STATE_DIR", "RAPIDAPI_KEY", "CATALOG_BACKOFF", "TRACING")}
    calls: list[dict] = []

    async def recording_call(self, tool, args, caller):
        entry = {"tool": tool, "args": dict(args), "caller": str(caller)}
        calls.append(entry)
        try:
            data = await saved_call(self, tool, args, caller)
        except Exception as e:  # noqa: BLE001   CatalogError: what the model was told
            entry.update(error=getattr(e, "code", type(e).__name__))
            raise
        entry.update(result=data)
        return data

    config.CATALOG_MCP_COMMAND = [sys.executable, str(FAKE_CATALOG), catalog_mode]
    os.environ.update(STATE_DIR=tempfile.mkdtemp(prefix="b_eval_"), RAPIDAPI_KEY="eval-not-a-real-key",
                      CATALOG_BACKOFF="0.01", TRACING="")
    tools.ToolExecutor.call = recording_call
    try:
        yield calls
    finally:
        config.CATALOG_MCP_COMMAND, tools.ToolExecutor.call = saved_cmd, saved_call
        for k, v in saved_env.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v


async def run_discover(question: str, catalog_mode: str = "ok", model=None) -> dict:
    """One discover request. model: None = real Groq; else a model object (the self-test's scripted one)."""
    saved_model = runtime.model
    if model is not None:
        runtime.model = lambda: model
    stats = requestlog.begin()
    started = time.monotonic()
    try:
        with fake_world(catalog_mode) as calls:
            req = contract.parse_request({"contract": "discovery/1", "operation": "discover",
                                          "request_id": f"eval-{int(time.time() * 1000) % 10 ** 9}",
                                          "params": {"question": question}})
            result, answer = await discover.discover(req)
    finally:
        runtime.model = saved_model
    route = discover.plan(question)
    return {"question": question, "catalog": catalog_mode, "skills": route["skills"], "tools_offered": route["tools"],
            "tool_calls": calls, "outcome": result["outcome"], "error": result.get("error"),
            "data": result.get("data") or {}, "answer": answer or "",
            "model_calls": stats.get("model_calls", 0), "input_tokens": stats.get("input_tokens", 0),
            "output_tokens": stats.get("output_tokens", 0), "seconds": round(time.monotonic() - started, 2)}
