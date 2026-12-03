"""ADR-010: one catalog-mcp kept for all requests (CATALOG_SESSION=warm, discovery_agent/warm.py)."""
import asyncio
import dataclasses

import pytest

from discovery_agent import requestlog, tools, warm
from discovery_agent.catalog.client import CatalogError

OP = tools.Caller("operation", "lookup_title")


def config_with_timeout(seconds):
    cfg = tools.tool_config()
    return tools.ToolConfig(cfg.version, {k: dataclasses.replace(v, timeout_s=seconds) for k, v in cfg.tools.items()})


async def request(title, cfg=None):
    """One request as the server runs it: its own executor and its own request-log counters."""
    stats = requestlog.begin()
    async with tools.ToolExecutor(cfg or tools.tool_config(), mode="warm") as ex:
        try:
            data = await ex.call("search_title", {"title": title}, OP)
            return data, stats
        except CatalogError as e:
            return e, stats


def run(coro_fn):
    async def go():
        try:
            return await coro_fn()
        finally:
            await warm.close()
    return asyncio.run(go())


def test_one_start_serves_many_requests(catalog_mode):
    catalog_mode("ok")

    async def go():
        first = await request("The Friend")
        rest = [await request("The Friend") for _ in range(3)]
        return first, rest, warm.sessions(tools.KNOWN_HANDLERS).starts
    (data, stats), rest, starts = run(go)
    assert data["matches"] and stats["catalog_starts"] == 1 and stats["catalog_start_ms"] > 0
    assert all(s["catalog_starts"] == 0 and d["matches"] for d, s in rest)
    assert starts == 1


def test_parallel_requests_share_the_one_start(catalog_mode):
    catalog_mode("ok")

    async def go():
        results = await asyncio.gather(*(request("The Friend") for _ in range(4)))
        return results, warm.sessions(tools.KNOWN_HANDLERS).starts
    results, starts = run(go)
    assert starts == 1 and sum(s["catalog_starts"] for _, s in results) == 1
    assert all(isinstance(d, dict) for d, _ in results)


def test_a_server_that_died_between_requests_is_replaced_and_the_call_retried(catalog_mode):
    catalog_mode("die_later")

    async def go():
        first = await request("exit after this")             # answers, then the process exits
        await asyncio.sleep(0.6)
        second = await request("The Friend")                 # the kept session is dead: restart + retry once
        third = await request("The Friend")
        return first, second, third, warm.sessions(tools.KNOWN_HANDLERS).starts
    (d1, _), (d2, s2), (d3, s3), starts = run(go)
    assert d1["matches"] and d2["matches"] and d3["matches"]
    assert s2["catalog_starts"] == 1 and s2["catalog_restarts"] == 1
    assert s3["catalog_starts"] == 0
    assert starts == 2


def test_a_request_that_kills_the_server_fails_after_one_retry_and_the_next_works(catalog_mode):
    catalog_mode("die_later")

    async def go():
        await request("The Friend")                          # start 1
        bad = await request("die now")                       # kills it; retried once on start 2, which it kills too
        good = await request("The Friend")                   # start 3
        return bad, good, warm.sessions(tools.KNOWN_HANDLERS).starts
    (e, stats), (data, good_stats), starts = run(go)
    assert isinstance(e, CatalogError) and e.code == "CATALOG_UNAVAILABLE"
    assert stats["catalog_starts"] == 1                       # it paid for ONE start, not more
    assert data["matches"] and good_stats["catalog_starts"] == 1
    assert starts == 3


def test_a_server_that_cannot_start_is_tried_again_by_the_next_request(catalog_mode, tmp_path):
    catalog_mode("crash_second")

    async def go():
        ok = await request("The Friend")                     # start 1
        await warm.close()
        failed = await request("The Friend")                 # start 2 exits at once
        again = await request("The Friend")                  # start 3 works
        return ok, failed, again
    (d1, _), (e, _), (d3, s3) = run(go)
    assert d1["matches"] and d3["matches"] and s3["catalog_starts"] == 1
    assert isinstance(e, CatalogError) and e.code == "CATALOG_UNAVAILABLE"


def test_two_timeouts_in_a_row_replace_a_stuck_server(catalog_mode, monkeypatch):
    catalog_mode("slow")
    monkeypatch.setenv("SLOW_S", "30")
    cfg = config_with_timeout(0.7)

    async def go():
        await request("The Friend", cfg)                     # start 1 (the handshake is not timed out by 0.7 s?)
        t1 = await request("slow one", cfg)
        t2 = await request("slow two", cfg)                  # second timeout in a row: replaced
        after = await request("The Friend", cfg)
        return t1, t2, after, warm.sessions(tools.KNOWN_HANDLERS).starts
    (e1, s1), (e2, s2), (data, s3), starts = run(go)
    assert e1.code == "TOOL_TIMEOUT" and e2.code == "TOOL_TIMEOUT"
    assert "catalog_restarts" not in s1 and s2["catalog_restarts"] == 1
    assert data["matches"] and s3["catalog_starts"] == 1 and starts == 2


def test_a_success_resets_the_timeout_count(catalog_mode, monkeypatch):
    catalog_mode("slow")
    monkeypatch.setenv("SLOW_S", "30")
    cfg = config_with_timeout(0.7)

    async def go():
        for title in ("slow one", "The Friend", "slow two", "The Friend"):
            await request(title, cfg)
        return warm.sessions(tools.KNOWN_HANDLERS).starts
    assert run(go) == 1


def test_close_stops_the_kept_server(catalog_mode):
    catalog_mode("ok")

    async def go():
        await request("The Friend")
        pool = warm.sessions(tools.KNOWN_HANDLERS)
        await warm.close()
        return pool._slots, warm._current
    slots, current = run(go)
    assert slots == {} and current is None


def test_per_request_mode_still_starts_one_per_request(catalog_mode):
    catalog_mode("ok")

    async def go():
        out = []
        for _ in range(2):
            stats = requestlog.begin()
            async with tools.ToolExecutor(tools.tool_config(), mode="per_request") as ex:
                await ex.call("search_title", {"title": "The Friend"}, OP)
            out.append(stats["catalog_starts"])
        return out
    assert asyncio.run(go()) == [1, 1]


def test_the_setting_is_checked(monkeypatch):
    import importlib
    from discovery_agent import config
    monkeypatch.setenv("CATALOG_SESSION", "sometimes")
    with pytest.raises(SystemExit):
        importlib.reload(config)
    monkeypatch.setenv("CATALOG_SESSION", "warm")
    importlib.reload(config)


def test_the_latency_report_shows_starts_and_replacements():
    import importlib.util
    from discovery_agent import config
    spec = importlib.util.spec_from_file_location("latency_report", config.BASE_DIR / "scripts" / "latency_report.py")
    report = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(report)
    rows = [{"ts": f"2026-12-03T10:00:0{i}", "operation": "lookup_title", "outcome": "ok", "duration_ms": 300,
             "tool_calls": 1, "catalog_starts": 1 if i == 0 else 0, "catalog_start_ms": 1200 if i == 0 else 0}
            for i in range(4)]
    rows[2]["catalog_restarts"] = 1
    text = report.report(rows)
    assert "25%" in text and "replaced 1 time(s)" in text
