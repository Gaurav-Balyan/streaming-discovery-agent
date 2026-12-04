# Streaming Discovery Agent (Agent B)

An independent A2A agent that finds where movies and series stream in India (Netflix, Prime Video) and
finds songs or videos on YouTube. It speaks the `discovery/1` contract. It cannot play anything and holds
no household or personal data.

Agent A (Household Watch Concierge, `../Watch Concierge`) will call it over A2A. Neither application
imports the other's code.

| | |
|---|---|
| Runtime | OpenAI Agents SDK, Groq as model provider via Chat Completions (ADR-003) |
| Interface | A2A 1.0 JSON-RPC (`a2a-sdk` 1.2.0), Agent Card at `/.well-known/agent-card.json` |
| Contract | `discovery/1`: `lookup_title`, `lookup_titles`, `search_youtube` (no model), `discover` (model) |
| Health | `/healthz` (up), `/readyz` (configuration complete) |
| Callers | Keycloak bearer token, audience `discovery-agent`, client `concierge-agent` (ADR-005); policy in `config/access.json` |
| Network | **127.0.0.1 only** until Phase 8 adds TLS |

Design records (contract, trust model, ADRs) live in the "Streamwise Concierge" project.

## Status: Phase 5 (caller authentication)

| Operation | Status |
|---|---|
| `lookup_title`, `lookup_titles`, `search_youtube` | Agent B's code calls its own catalog-mcp (stdio subprocess, ADR-006); no model. |
| `discover` | Groq model via the OpenAI Agents SDK chooses the searches (40 s). The `result` data is built by code from the tool outputs only; the model's prose is a separate, untrusted `answer` artifact. |

### Skills (`discovery_agent/skills/*.md`)

| Skill | Tools | Turns |
|---|---|---|
| `title-discovery` | `search_title` | 4 |
| `youtube-discovery` | `search_youtube` | 3 |

`discover` picks skills by code from each skill's `keywords` (no model call): one skill's cue → that
skill; several → all of them in one run; no cue → all. Only the selected skills' instructions are loaded
(the registry reads headers at startup, bodies on first use), and only their tools are offered. An
invalid skill file stops the server from starting.

### Approved tools (`config/mcp_tools.json`)

Every catalog call — from a lookup operation or from the model in `discover` — goes through one
controlled path (`discovery_agent/tools.py`): approved tool → caller allowed (operation or skill) →
permission → arguments valid against the **configured** schema → timeout → bounded retry (read tools only).
The model is shown the configured description and schema, never the server's. A server is named by a
handler key mapped in code; the file cannot name a program to run. At startup the configured tools are
checked against the running catalog-mcp; any invalid file or mismatch stops the server.

Every request's params and every result are validated against `schemas/discovery-1.schema.json`
(the contract's source of truth). A result that breaks it is never sent.

The catalog (RapidAPI lookup with cache, retries, circuit breaker and stale fallback; YouTube via yt-dlp)
moved here from Agent A's `servers/catalog/` (Phase 2). Since Phase 6 it is the only catalog: Agent A
has no copy, and reaches this agent only through its URL and a Keycloak token. Each repo starts itself.

## Setup (Windows, Conda)

```powershell
conda create -n discovery-agent python=3.12 -y
conda activate discovery-agent
pip install -r requirements.txt
copy .env.example .env      # then fill in RAPIDAPI_KEY, GROQ_API_KEY (separate from Agent A's) and GROQ_MODEL
```

## Run

```powershell
.\start-discovery-agent.ps1        # checks the token issuer and the port, then runs the line below
python -m discovery_agent          # the same, without the checks
# http://127.0.0.1:8010/healthz
# http://127.0.0.1:8010/.well-known/agent-card.json
```

Try it against the real providers (in a second terminal, server running; Keycloak must be up — the
script gets a `concierge-agent` token, standing in for Agent A):

```powershell
python scripts/ask.py lookup_title "The Friend" 2025
python scripts/ask.py lookup_titles "Inception" "Dune" "zzzxqq"
python scripts/ask.py search_youtube "tum hi ho arijit singh"
python scripts/ask.py discover "Is Game Changer from 2025 on Prime, and find tum hi ho on YouTube"
python scripts/ask.py --no-token lookup_title "The Friend"     # HTTP 401
```

## Trace (Phase 7c)

With `TRACING=jaeger` (in `.env` or the window), Agent B sends its spans to Jaeger (`OTLP_ENDPOINT`, default
`http://localhost:4318`). A request from Agent A carries a W3C `traceparent` header, so Agent B's spans (and
catalog-mcp's, carried over MCP) join Agent A's trace: one trace from Agent A's graph down to the catalog lookup.
Services in Jaeger: `streaming-discovery-agent`, `catalog-mcp`.

## Numbers (Phase 7d)

Each A2A request that reaches Agent B's executor is one JSON line in `logs/requests.jsonl` (`REQUEST_LOG`;
empty = none): request_id, trace_id, caller, operation, outcome, code, duration, tool calls, model calls,
catalog-mcp starts and their cost. Ids, codes, counts and times only. Refusals before that (401/403/429) are
in the audit log. Per operation, p50 / p95 / max and error rates:

```powershell
python scripts/latency_report.py
python scripts/latency_report.py --since 2026-12-02
```

**One catalog-mcp for all requests (ADR-010, Phase 7f).** By default (`CATALOG_SESSION=warm`) Agent B starts
catalog-mcp on the first request that needs it and keeps it; later requests skip the start (1.2 s on Windows).
If it dies, the next call starts a new one and is retried once; after 2 tool timeouts in a row it is replaced.
The report's `started` column shows how many requests paid for a start. `CATALOG_SESSION=per_request` gives
the old behaviour (one catalog-mcp per request).

## Container image (Phase 8b)

The image holds only the runtime (`discovery_agent/`, `config/`, `schemas/`), runs as a non-root user, and writes
its request lines to stdout. Inside the container Agent B listens on `0.0.0.0`, which it allows only when
`DISCOVERY_PUBLIC_URL` is `https://...` (a TLS ingress in front, as in Azure Container Apps) or
`http://127.0.0.1:<port>` (a local test published on this PC only).

```powershell
docker build -t streaming-discovery-agent:8b .
docker run --rm --name agent-b -p 127.0.0.1:8010:8010 --env-file .env `
  -e DISCOVERY_HOST=0.0.0.0 -e DISCOVERY_PUBLIC_URL=http://127.0.0.1:8010 -e REQUEST_LOG=- -e STATE_DIR=/app/.state `
  -e TRACING= -e OIDC_ISSUER=http://localhost:8080/realms/household `
  -e OIDC_JWKS_URL=http://host.docker.internal:8080/realms/household/protocol/openid-connect/certs `
  streaming-discovery-agent:8b
python scripts\ask.py lookup_title "The Friend" 2025         # from another window, as before
```

* `--env-file` keeps quotation marks as part of a value: write `KEY=value` in `.env`, never `KEY="value"`.
* `OIDC_JWKS_URL` is for this local test only: Keycloak's tokens name `http://localhost:8080` as issuer, but from
  inside the container Keycloak is `host.docker.internal`. In Azure the issuer is Microsoft Entra ID and the keys
  are found through its discovery document.
* The catalog cache (`.state`) lives in the container and is lost when it stops: it is a cache, not data.

## Evals (Phase 7e)

What `discover` does with a question, against the REAL model (Groq) and the FAKE catalog: which skills it
routes to, which tools it calls with which arguments, whether every title in its answer came from a tool in
that run, failures never reported as "not found", and a hostile video title. 13 cases, several repetitions
each (pass rates, flaky cases, model calls and tokens per run); provider rate limits are retried and kept
out of the pass rates.

```powershell
python evals/selftest.py                     # the checks themselves (no model): also runs in the test suite
python evals/run_evals.py --reps 3 --label groq
python evals/run_evals.py --only 5,10 --show
python evals/run_evals.py --compare evals/results/<A>.json evals/results/<B>.json
```

## Test

```powershell
python -m pytest -q
```

The tests need no network, no keys and no Agent A: the A2A app runs in-process and the catalog-mcp
subprocess is the real server with fake providers (`tests/fake_catalog_server.py`).
