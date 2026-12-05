"""
Agent B's A2A server: Agent Card, JSON-RPC endpoint, /healthz and /readyz.

    GET  /.well-known/agent-card.json   discovery: who this agent is, one skill per discovery/1 operation
    POST /                              A2A JSON-RPC: one message (a data part) -> one task
    GET  /healthz                       the process is up
    GET  /readyz                        configuration is complete (names of missing settings, never values)

Authentication (Phase 5, auth.py): every POST to / needs a Keycloak bearer token for audience
discovery-agent from an allowed client; the card and health checks are public.

Task outcomes (contract §4):
    no verified caller in the context  -> task REJECTED   (UNAUTHENTICATED; defence in depth)
    operation not allowed for caller  -> task REJECTED   (FORBIDDEN_OPERATION)
    contract not discovery/1          -> task REJECTED   (UNSUPPORTED_CONTRACT)
    caller over discover_per_minute   -> task COMPLETED, result outcome "rate_limited" (CALLER_RATE_LIMITED)
    envelope or params invalid        -> task COMPLETED, result outcome "invalid_input"
    lookup_title / lookup_titles /
    search_youtube (Phase 2, no model)-> task COMPLETED, result outcome ok | rate_limited | provider_error
    discover (Phase 2b, Groq model)   -> task COMPLETED, result + untrusted `answer` text artifact
    a result that breaks the schema   -> task FAILED     (INTERNAL_ERROR: never sent)
    operation over its budget         -> task COMPLETED, result outcome "provider_error" (DEADLINE; budgets.py)
    unexpected crash                  -> task FAILED     (INTERNAL_ERROR; no internals in the message)

Run: python -m discovery_agent      (127.0.0.1:DISCOVERY_PORT, default 8010)
"""
import asyncio
import contextlib
import logging

from a2a.helpers import (get_data_parts, new_data_part, new_task_from_user_message, new_text_message,
                         new_text_part)
from a2a.server.agent_execution import AgentExecutor, RequestContext
from a2a.server.events import EventQueue
from a2a.server.request_handlers import DefaultRequestHandler
from a2a.server.routes import create_agent_card_routes, create_jsonrpc_routes
from a2a.server.tasks import InMemoryTaskStore, TaskUpdater
from a2a.types import (AgentCapabilities, AgentCard, AgentInterface, AgentSkill, HTTPAuthSecurityScheme,
                       SecurityRequirement, SecurityScheme, StringList, TaskState)
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.routing import Route

from discovery_agent import auth, budgets, config, discover, operations, requestlog, skills, tools, tracing, warm
from discovery_agent.contract import (CONTRACT, OPERATIONS, ContractError, envelope, error, parse_request,
                                      validate_result)

log = logging.getLogger("discovery_agent")


def agent_card(url: str) -> AgentCard:
    skills = [
        AgentSkill(id=op, name=op.replace("_", " "), description=desc,
                   tags=["discovery", f"contract:{CONTRACT}", "model" if needs_model else "no-model"],
                   input_modes=["application/json"], output_modes=["application/json"])
        for op, (needs_model, desc) in OPERATIONS.items()
    ]
    return AgentCard(
        name=config.AGENT_NAME,
        description=("Finds where movies and series stream in India (Netflix, Prime Video) and songs or videos on "
                     f"YouTube. Speaks {CONTRACT}. Cannot play anything; holds no household or personal data."),
        version=config.AGENT_VERSION,
        default_input_modes=["application/json"],
        default_output_modes=["application/json"],
        capabilities=AgentCapabilities(streaming=False),
        security_schemes={"bearer": SecurityScheme(http_auth_security_scheme=HTTPAuthSecurityScheme(
            scheme="Bearer", bearer_format="JWT",
            description=f"OAuth 2 client-credentials token from {config.OIDC_ISSUER}, audience {config.AUDIENCE}"))},
        security_requirements=[SecurityRequirement(schemes={"bearer": StringList(list=[])})],
        supported_interfaces=[AgentInterface(protocol_binding="JSONRPC", url=url, protocol_version="1.0")],
        skills=skills,
    )


class DiscoveryExecutor(AgentExecutor):
    async def execute(self, context: RequestContext, event_queue: EventQueue) -> None:
        # Phase 7d: one JSON line per request (requestlog.py), whatever the way out.
        stats, f = requestlog.begin(), {}
        try:
            await self._execute(context, event_queue, f)
        finally:
            requestlog.write(stats, trace_id=tracing.trace_id(), **f)

    async def _execute(self, context: RequestContext, event_queue: EventQueue, f: dict) -> None:
        """f: the fields of this request's log line, filled in on the way."""
        task = context.current_task or new_task_from_user_message(context.message)
        if not context.current_task:
            await event_queue.enqueue_event(task)
        updater = TaskUpdater(event_queue=event_queue, task_id=task.id, context_id=task.context_id)
        await updater.update_status(state=TaskState.TASK_STATE_WORKING)
        caller = (context.call_context.state.get("caller") if context.call_context else None)
        if caller is None:                          # the middleware guarantees one; never trust its absence
            f.update(outcome="rejected", code="UNAUTHENTICATED")
            auth.audit("denied", code="UNAUTHENTICATED")
            await updater.update_status(state=TaskState.TASK_STATE_REJECTED,
                                        message=new_text_message("UNAUTHENTICATED: no verified caller"))
            return
        caller_policy = auth.policy().callers.get(caller.client)
        f["caller"] = caller.client
        try:
            data = get_data_parts(context.message.parts)
            if len(data) != 1:
                raise ContractError("INVALID_INPUT", f"expected exactly one data part, got {len(data)}")
            request = parse_request(data[0])
        except ContractError as e:
            if e.code == "UNSUPPORTED_CONTRACT":
                f.update(outcome="rejected", code=e.code)
                await updater.update_status(state=TaskState.TASK_STATE_REJECTED,
                                            message=new_text_message(f"{e.code}: {e.message}"))
                return
            result = envelope(e.request.get("operation"), e.request.get("request_id"), "invalid_input",
                              error=error(e.code, e.message))
            f.update(operation=result["operation"], request_id=result["request_id"], outcome="invalid_input", code=e.code)
            await self._complete(updater, result)
            return
        except Exception:  # noqa: BLE001   never a hang, never internals in the reply
            log.exception("unexpected error while reading the request")
            f.update(outcome="failed", code="INTERNAL_ERROR")
            await updater.update_status(state=TaskState.TASK_STATE_FAILED,
                                        message=new_text_message("INTERNAL_ERROR: the request could not be processed"))
            return

        who = {"client": caller.client, "operation": request.operation, "request_id": request.request_id}
        f.update(operation=request.operation, request_id=request.request_id)
        if caller_policy is None or request.operation not in caller_policy.operations:
            f.update(outcome="rejected", code="FORBIDDEN_OPERATION")
            auth.audit("denied", code="FORBIDDEN_OPERATION", **who)
            await updater.update_status(state=TaskState.TASK_STATE_REJECTED, message=new_text_message(
                f"FORBIDDEN_OPERATION: {caller.client} may not use {request.operation}"))
            return
        if request.operation == "discover" and not auth.limiter.allow(caller.client, "discover",
                                                                      caller_policy.discover_per_minute):
            f.update(outcome="rate_limited", code="CALLER_RATE_LIMITED")
            auth.audit("denied", code="CALLER_RATE_LIMITED", **who)
            await self._complete(updater, envelope(request.operation, request.request_id, "rate_limited",
                                                   error=error("CALLER_RATE_LIMITED", "too many discover requests")))
            return
        auth.audit("allowed", **who)
        budget = config.OPERATION_BUDGET_S[request.operation]       # Phase 7: below the caller's deadline
        f["budget_s"] = budget
        with tracing.span(f"operation {request.operation}",
                          {"discovery.operation": request.operation, "discovery.request_id": request.request_id,
                           "discovery.caller": caller.client, "discovery.budget_s": budget}) as op_span:
            result, answer = await self._run(request, caller_policy, budget)
            if result is None:
                tracing.failed(op_span, "INTERNAL_ERROR")
            else:
                err = result.get("error") or {}
                tracing.set_attrs(op_span, {"discovery.outcome": result["outcome"],
                                            "discovery.error_code": err.get("code")})
                if result["outcome"] != "ok":
                    tracing.failed(op_span, f"{result['outcome']} {err.get('code', '')}")
        if result is None:
            f.update(outcome="failed", code="INTERNAL_ERROR")
            await updater.update_status(state=TaskState.TASK_STATE_FAILED,
                                        message=new_text_message("INTERNAL_ERROR: the request could not be processed"))
            return
        f.update(outcome=result["outcome"], code=(result.get("error") or {}).get("code"))
        items = (result.get("data") or {}).get("items")
        if items is not None:                       # a batch: how many titles, how many per-item errors
            f.update(items=len(items), errors=sum(i["status"] == "error" for i in items))
        log.info("request_id=%s operation=%s outcome=%s", request.request_id, request.operation, result["outcome"])
        await self._complete(updater, result, answer)

    @staticmethod
    async def _run(request, caller_policy, budget: float):
        """(result, answer). result None = an unexpected crash (logged; the task is FAILED)."""
        answer = None
        try:
            if request.operation == "discover":
                result, answer = await asyncio.wait_for(discover.discover(request, caller_policy.permissions), budget)
            else:
                result = await asyncio.wait_for(
                    operations.HANDLERS[request.operation](request, caller_policy.permissions), budget)
        except TimeoutError:
            # Out of time: ANSWER (a clean result the caller can explain) rather than make the caller time out.
            log.warning("request_id=%s operation=%s: budget of %gs used up", request.request_id, request.operation, budget)
            result, answer = envelope(request.operation, request.request_id, "provider_error", error=error(
                "DEADLINE", f"Agent B ran out of time ({budget:g}s); try again later")), None
        except Exception:  # noqa: BLE001
            log.exception("request_id=%s operation=%s: unexpected error", request.request_id, request.operation)
            return None, None
        return result, answer

    @staticmethod
    async def _complete(updater: TaskUpdater, result: dict, answer: str | None = None) -> None:
        """Send the result artifact, but ONLY if it matches the schema (B2: never send a broken result).
        `answer` (discover only): the model's text, a separate artifact that Agent A treats as untrusted."""
        try:
            validate_result(result)
        except ValueError as e:
            log.error("request_id=%s: %s", result.get("request_id"), e)
            await updater.update_status(state=TaskState.TASK_STATE_FAILED,
                                        message=new_text_message("INTERNAL_ERROR: the result failed validation"))
            return
        await updater.add_artifact(name="result", parts=[new_data_part(result, media_type="application/json")])
        if answer:
            await updater.add_artifact(name="answer", parts=[new_text_part(text=answer, media_type="text/plain")])
        await updater.update_status(state=TaskState.TASK_STATE_COMPLETED)

    async def cancel(self, context: RequestContext, event_queue: EventQueue) -> None:
        raise NotImplementedError("cancel is not supported")


async def healthz(_: Request) -> JSONResponse:
    return JSONResponse({"status": "ok", "agent": config.AGENT_NAME, "version": config.AGENT_VERSION,
                         "contract": CONTRACT})


async def readyz(_: Request) -> JSONResponse:
    missing = config.missing_for_model() + config.missing_for_catalog()
    body = {"ready": not missing, "missing": missing}
    return JSONResponse(body, status_code=200 if not missing else 503)


@contextlib.asynccontextmanager
async def _lifespan(app):
    yield
    await warm.close()                                 # ADR-010: stop the kept catalog-mcp on shutdown


def build_app(url: str):
    card = agent_card(url)
    handler = DefaultRequestHandler(agent_executor=DiscoveryExecutor(), task_store=InMemoryTaskStore(),
                                    agent_card=card)
    app = Starlette(lifespan=_lifespan, routes=[*create_agent_card_routes(card),
                            *create_jsonrpc_routes(handler, "/", context_builder=auth.CallerContextBuilder()),
                            Route("/healthz", healthz), Route("/readyz", readyz)])
    # Phase 7c: the trace middleware is OUTSIDE auth, so refused requests are traced too (with the reason).
    return tracing.TraceMiddleware(auth.AuthMiddleware(app, protected_paths=("/",)), traced_paths=("/",))


def main():
    import uvicorn
    host = config.check_host(config.HOST)
    try:
        loaded = skills.registry().metadata()          # fail closed: an invalid skill file stops the start
    except skills.SkillError as e:
        raise SystemExit(f"skill configuration error: {e}") from None
    try:
        access = auth.policy()                         # fail closed: invalid access.json stops the start
    except auth.AccessConfigError as e:
        raise SystemExit(f"access configuration error: {e}") from None
    try:
        tool_cfg = tools.tool_config()                 # fail closed: invalid mcp_tools.json stops the start
    except tools.ToolConfigError as e:
        raise SystemExit(f"tool configuration error: {e}") from None
    try:                                               # Phase 7: the time limits must nest, or no start
        problems = budgets.check(budgets.load(), {n: s.timeout_s for n, s in tool_cfg.tools.items()})
    except budgets.BudgetError as e:
        raise SystemExit(f"budget configuration error: {e}") from None
    if problems:
        raise SystemExit("time budgets do not nest:\n  " + "\n  ".join(problems))
    import asyncio
    problems = asyncio.run(tools.verify_server(tool_cfg))   # configured tools must match the live server
    if problems:
        raise SystemExit("tool configuration does not match the catalog server:\n  " + "\n  ".join(problems))
    url = config.PUBLIC_URL or f"http://{host}:{config.PORT}"   # Phase 8b: the https address callers use
    traced = tracing.setup(config.AGENT_NAME)          # Phase 7c: TRACING=jaeger exports spans (OTLP)
    if config.REQUEST_LOG:
        requestlog.to_file(config.REQUEST_LOG)         # Phase 7d: one JSON line per request
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    logging.getLogger("httpx").setLevel(logging.WARNING)      # JWKS fetches: no URLs with noise in the log
    if config.CATALOG_FAKE:
        if host not in config.LOCAL_ONLY_HOSTS:
            raise SystemExit("CATALOG_FAKE (test mode) is refused unless Agent B listens on 127.0.0.1")
        print(f"TEST MODE: fake catalog ({config.CATALOG_FAKE}); no real titles or videos", flush=True)
    print(f"{config.AGENT_NAME} (A2A, {CONTRACT}) on {url}  card: {url}/.well-known/agent-card.json  "
          f"({'behind HTTPS, listening on ' + host + ':' + str(config.PORT) if config.PUBLIC_URL else 'this PC only'}; "
          f"tokens from {config.OIDC_ISSUER}, audience {', '.join(config.AUDIENCES)})", flush=True)
    print("callers: " + ", ".join(f"{name} {sorted(p.operations)}" for name, p in access.callers.items()), flush=True)
    print("skills: " + ", ".join(f"{m.name} {m.version} {list(m.tools)}" for m in loaded), flush=True)
    print(f"tools (mcp_tools.json {tool_cfg.version}, verified against catalog-mcp): "
          + ", ".join(sorted(tool_cfg.tools)), flush=True)
    print("budgets (budgets.json): " + ", ".join(f"{op} {s:g}s" for op, s in config.OPERATION_BUDGET_S.items())
          + f"; tool timeouts {', '.join(f'{n} {s.timeout_s:g}s' for n, s in sorted(tool_cfg.tools.items()))}",
          flush=True)
    print(f"catalog sessions: {config.CATALOG_SESSION}"
          + (" (one catalog-mcp kept for all requests, started on first use; ADR-010)"
             if config.CATALOG_SESSION == "warm" else " (one catalog-mcp per request)"), flush=True)
    print("tracing: " + (f"on (TRACING={','.join(sorted(tracing.modes()))})" if traced else "off (set TRACING=jaeger or azure)"),
          flush=True)
    try:
        uvicorn.run(build_app(url), host=host, port=config.PORT, log_level="warning")
    finally:
        tracing.finish()
