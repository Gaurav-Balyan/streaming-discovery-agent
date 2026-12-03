"""
ADR-010: one long-lived catalog-mcp session, shared by every request (CATALOG_SESSION=warm, the default).

Before, every request started its own catalog-mcp and closed it at the end: 1.2 s per request on Windows
(Phase 7d), plus about 2 s to close one left busy by an abandoned call. Now a server is started once and
kept; the tool checks, timeouts and retries in tools.ToolExecutor are unchanged.

HOW
    * The session is opened and closed by its own KEEPER task (the MCP client must be closed by the task that
      opened it); requests only borrow it. A start happens on the first request that needs it.
    * A session whose process died (the call fails at protocol level: CatalogDisconnected) is discarded; the
      executor starts a new one and retries that call ONCE, so a request pays for at most one start.
    * After TIMEOUTS_BEFORE_RESTART tool timeouts in a row the session is treated as stuck and replaced.
    * A discarded session is closed in the background (CLOSE_GRACE_S), so no request waits for the close.
    * Sessions belong to one event loop (the server has one; each test's asyncio.run has its own).
"""
import asyncio
import logging
import time

from discovery_agent.catalog.client import CatalogError

log = logging.getLogger("discovery_agent.warm")

TIMEOUTS_BEFORE_RESTART = 2
# How long a discarded session may take to close before it is cancelled. Nobody waits for it (it closes in the
# background), so this is not close_s: it must exceed the MCP client's own wait for the process to exit
# (2 s, then it terminates it), or a cancel lands mid-close and leaves the pipes open (seen on Windows).
CLOSE_GRACE_S = 10


class _Slot:
    def __init__(self):
        self.session = None
        self.stop: asyncio.Event | None = None
        self.task: asyncio.Task | None = None
        self.timeouts_in_row = 0
        self.started_at = 0.0


class WarmSessions:
    """handler key -> one live session, for the current event loop."""

    def __init__(self, factories: dict):
        self._factories = factories              # tools.KNOWN_HANDLERS: the only servers that can be started
        self._slots: dict[str, _Slot] = {}
        self._lock = asyncio.Lock()
        self._closing: set[asyncio.Task] = set()
        self.loop = asyncio.get_running_loop()
        self.starts = 0
        self.restarts = 0

    async def get(self, handler: str, handshake_timeout: float):
        """(session, started_now). Starts the server if there is none. Raises CatalogError if it cannot."""
        async with self._lock:
            slot = self._slots.get(handler)
            if slot and slot.session is not None and not slot.task.done():
                return slot.session, False
            if slot:
                self._discard_locked(handler, "its process ended")
            slot = _Slot()
            ready = self.loop.create_future()
            slot.stop = asyncio.Event()
            slot.task = asyncio.create_task(self._keep(handler, slot, ready), name=f"warm {handler}")
            try:
                session = await ready
                # The MCP handshake happens on the first request: do it now, so a server that starts but
                # cannot answer fails here (as in per-request mode).
                try:
                    await asyncio.wait_for(session.list_tools(), handshake_timeout)
                except Exception as e:  # noqa: BLE001
                    raise CatalogError("CATALOG_UNAVAILABLE",
                                       f"the catalog service started but did not answer ({type(e).__name__})") from e
            except BaseException:
                slot.stop.set()
                self._track(slot.task)
                raise
            slot.session, slot.started_at = session, time.monotonic()
            self._slots[handler] = slot
            self.starts += 1
            log.info("%s started and kept for later requests (start %d)", handler, self.starts)
            return session, True

    async def _keep(self, handler, slot, ready):
        try:
            async with self._factories[handler]() as session:
                ready.set_result(session)
                await slot.stop.wait()
        except BaseException as e:  # noqa: BLE001
            if not ready.done():
                ready.set_exception(e if isinstance(e, CatalogError) else
                                    CatalogError("CATALOG_UNAVAILABLE", f"the catalog service could not start ({type(e).__name__})"))
            elif not isinstance(e, asyncio.CancelledError):
                log.warning("%s session ended: %s", handler, type(e).__name__)
        finally:
            slot.session = None

    # -------------------------------------------------------------- health, as seen by the executor
    def ok(self, handler: str, session) -> None:
        slot = self._slots.get(handler)
        if slot and slot.session is session:
            slot.timeouts_in_row = 0

    def timed_out(self, handler: str, session) -> bool:
        """Count a tool timeout; True if the session was replaced because it seems stuck."""
        slot = self._slots.get(handler)
        if not slot or slot.session is not session:
            return False
        slot.timeouts_in_row += 1
        if slot.timeouts_in_row >= TIMEOUTS_BEFORE_RESTART:
            self.discard(handler, session, f"{slot.timeouts_in_row} tool timeouts in a row")
            return True
        return False

    def discard(self, handler: str, session, reason: str) -> bool:
        """Drop this session (if it is still the current one). The next get() starts a new one."""
        slot = self._slots.get(handler)
        if not slot or slot.session is not session:
            return False                          # someone else already replaced it
        self._discard_locked(handler, reason)
        return True

    def _discard_locked(self, handler: str, reason: str) -> None:
        slot = self._slots.pop(handler, None)
        if slot is None:
            return
        self.restarts += 1
        log.warning("%s discarded (%s); the next call starts a new one", handler, reason)
        slot.session = None
        slot.stop.set()
        self._track(slot.task)

    def _track(self, task):
        """Let a discarded session close in the background, within CLOSE_GRACE_S; then cancel it."""
        async def close():
            done, _ = await asyncio.wait({task}, timeout=CLOSE_GRACE_S)
            if not done:                         # still not closed: cancel, and let the cancel kill the process
                task.cancel()
                await asyncio.wait({task}, timeout=CLOSE_GRACE_S)
        t = asyncio.create_task(close())
        self._closing.add(t)
        t.add_done_callback(self._closing.discard)

    async def close(self) -> None:
        """Stop every kept server (server shutdown, end of a test)."""
        async with self._lock:
            for handler in list(self._slots):
                slot = self._slots.pop(handler)
                slot.stop.set()
                self._track(slot.task)
        if self._closing:
            await asyncio.gather(*self._closing, return_exceptions=True)


_current: WarmSessions | None = None


def sessions(factories: dict) -> WarmSessions:
    """The kept sessions of the running event loop (a new set for a new loop)."""
    global _current
    loop = asyncio.get_running_loop()
    if _current is None or _current.loop is not loop:
        _current = WarmSessions(factories)
    return _current


async def close() -> None:
    global _current
    if _current is not None and _current.loop is asyncio.get_running_loop():
        await _current.close()
    _current = None
