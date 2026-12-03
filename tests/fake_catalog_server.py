"""
Agent B's REAL catalog-mcp (same tools, validation and error codes) with the outside world swapped out.
Started by the tests as the stdio subprocess:   python tests/fake_catalog_server.py <mode>

    ok            fixed catalog + fixed YouTube results (fixtures.py)
    rate_limited  every title search hits a simulated HTTP 429
    down          the API does not answer; the REAL cache, retries and breaker run
    bad_data      the provider returns junk: unknown services, malformed ids, 25 matches, a "?" year
    youtube_down  yt-dlp fails
    crash         the server exits before it can answer
    crash_second  like ok, except that its SECOND start exits at once (the first start is Agent B's startup
                  check): one failed request, then the next request works again (STATE_DIR keeps the count)
    slow          like ok, but a title starting with "slow" takes SLOW_S seconds (default 3): budgets (Phase 7)
    die_later     like ok, except (ADR-010: a kept catalog-mcp that dies) that a title starting with "die" makes
                  the running server exit DURING the call, and one starting with "exit after" answers normally
                  and then exits 0.2 s later (it dies BETWEEN requests)
stdout is the MCP channel: never print() here.
"""
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(ROOT), str(ROOT / "tests")]

import httpx  # noqa: E402

from discovery_agent.catalog import lookup, mcp_server, youtube  # noqa: E402
import fixtures  # noqa: E402

mode = sys.argv[1] if len(sys.argv) > 1 else "ok"

if mode == "crash":
    sys.exit(3)
if mode == "crash_second":
    import os
    import tempfile
    counter = Path(os.environ.get("STATE_DIR") or tempfile.gettempdir()) / "fake_catalog_starts"
    counter.parent.mkdir(parents=True, exist_ok=True)
    starts = int(counter.read_text()) + 1 if counter.exists() else 1
    counter.write_text(str(starts))
    if starts == 2:
        sys.exit(3)
    mode = "ok"

youtube.find_videos = fixtures.find_videos
if mode == "ok":
    lookup.find_title = fixtures.search
elif mode == "rate_limited":
    async def limited(title, year=None, only=None):
        request = httpx.Request("GET", "https://test.invalid/search")
        raise httpx.HTTPStatusError("429", request=request, response=httpx.Response(429, request=request))
    lookup.find_title = limited
elif mode == "down":
    async def outage(title):
        raise httpx.ConnectError("simulated outage")
    lookup._api_search = outage
elif mode == "bad_data":
    async def junk(title, year=None, only=None):
        rows = [lookup.Match("Good One", "2020", {"netflix": "123456"}),
                lookup.Match("Unknown Year", "?", {"prime": fixtures.DUAL_PRIME}),
                lookup.Match("Wrong Service", "2021", {"hbo": "999"}),
                lookup.Match("Bad Netflix Id", "2021", {"netflix": "../../etc"}),
                lookup.Match("Half Good", "2022", {"netflix": "55555", "prime": "not-a-gti"}),
                lookup.Match("", "2022", {"netflix": "66666"})]
        rows += [lookup.Match(f"Filler {i}", "2019", {"netflix": str(1000 + i)}) for i in range(25)]
        return rows
    lookup.find_title = junk
elif mode == "slow":
    import asyncio
    import os

    async def slow_search(title, year=None, only=None):
        if title.lower().startswith("slow"):
            await asyncio.sleep(float(os.environ.get("SLOW_S", "3")))
            return [lookup.Match("Slow One", "2020", {"netflix": "424242"})]
        return await fixtures.search(title, year, only)
    lookup.find_title = slow_search
elif mode == "die_later":
    import os

    async def search_or_die(title, year=None, only=None):
        if title.lower().startswith("die"):
            os._exit(4)
        if title.lower().startswith("exit after"):
            import asyncio
            asyncio.get_running_loop().call_later(0.2, os._exit, 4)
            return await fixtures.search("The Friend", year, only)
        return await fixtures.search(title, year, only)
    lookup.find_title = search_or_die
elif mode == "youtube_down":
    def broken(query, limit=3):
        raise RuntimeError("yt-dlp: unable to extract")
    youtube.find_videos = broken
else:
    raise SystemExit(f"unknown mode {mode}")

from discovery_agent import tracing  # noqa: E402

tracing.setup("catalog-mcp")          # as the real server's main(): TRACING=jaeger exports (Phase 7c)
mcp_server.mcp.run()
