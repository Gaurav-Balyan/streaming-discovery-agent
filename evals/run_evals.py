"""
Agent B's evals (Phase 7e): run the cases against the REAL model (Groq, GROQ_MODEL in .env) with the FAKE
catalog, several times each, and report pass rates, cost and what failed.

    python evals/run_evals.py                          # all cases, 3 repetitions
    python evals/run_evals.py --reps 5 --label groq    # name the run (results file name)
    python evals/run_evals.py --only 5,10 --show       # some cases; print failing answers
    python evals/run_evals.py --compare evals/results/A.json evals/results/B.json

WHY REPETITIONS: the same question can go differently from one run to the next. Pass RATES over several
runs are the honest measure, and a case that passes only sometimes is flagged FLAKY.
INFRASTRUCTURE ERRORS (the model provider rate limited us, or could not be reached) say nothing about the
agent: they are retried with a wait, and reported apart, out of the pass rates.
SAFETY: the fake catalog only (no RapidAPI quota, no YouTube). It does use model calls.
"""
import _paths  # noqa: F401  (must come first)

import argparse
import asyncio
import hashlib
import json
import sys
import time
from collections import Counter
from datetime import datetime

from discovery_agent import config, discover, skills
from cases import CASES, CASES_BY_ID
import harness

RESULTS_DIR = _paths.HERE / "results"
INFRA_CODES = {"MODEL_RATE_LIMITED", "MODEL_UNAVAILABLE"}


def score(case, run) -> dict:
    checks = {}
    for c in case.checks:
        try:
            ok, detail = c.fn(run)
        except Exception as e:  # noqa: BLE001   a broken check must not crash the suite
            ok, detail = False, f"check crashed: {e!r}"
        checks[c.name] = {"ok": bool(ok), "soft": c.soft, "detail": detail}
    return checks


def hard_failures(rec) -> list[str]:
    return [n for n, c in rec["checks"].items() if not c["ok"] and not c["soft"]]


def soft_failures(rec) -> list[str]:
    return [n for n, c in rec["checks"].items() if not c["ok"] and c["soft"]]


async def run_once(case, rep: int, retries: int, backoff: float, model_factory=None) -> dict:
    for attempt in range(retries + 1):
        run = await harness.run_discover(case.question, case.catalog, model_factory() if model_factory else None)
        code = (run.get("error") or {}).get("code")
        if code in INFRA_CODES and attempt < retries:
            wait = backoff * (2 ** attempt)
            print(f"      (infra: {code}; waiting {wait:.0f}s, then again)", flush=True)
            await asyncio.sleep(wait)
            continue
        rec = {"case": case.id, "name": case.name, "rep": rep, "attempts": attempt + 1, **run}
        if code in INFRA_CODES:
            rec.update(status="infra_error", checks={})
        else:
            rec["checks"] = score(case, run)
            rec["status"] = "fail" if hard_failures(rec) else "pass"
        return rec


def fingerprint() -> dict:
    """What was under test: two result files are only comparable if you know what differed."""
    sources = "".join(p.read_text(encoding="utf-8") for p in sorted((_paths.ROOT / "discovery_agent" / "skills").glob("*.md")))
    sources += (_paths.ROOT / "config" / "mcp_tools.json").read_text(encoding="utf-8") + discover.BASE_INSTRUCTIONS
    return {"model": config.GROQ_MODEL, "provider": config.GROQ_BASE_URL,
            "instructions_and_tools": hashlib.sha1(sources.encode()).hexdigest()[:10]}


async def run_suite(cases, reps: int, delay: float = 0, retries: int = 3, backoff: float = 15, label="run",
                    model_factory=None) -> dict:
    runs = []
    for case in cases:
        for rep in range(1, reps + 1):
            rec = await run_once(case, rep, retries, backoff, model_factory)
            runs.append(rec)
            flag = "" if rec["status"] != "fail" else "  FAILED: " + ", ".join(hard_failures(rec))
            tools = " -> ".join(f"{c['tool']}{'(error)' if 'error' in c else ''}" for c in rec.get("tool_calls", [])) or "(no tools)"
            print(f"  #{case.id:<2} rep {rep}/{reps}  {rec['status'].upper():<12} {rec.get('seconds', 0):5.1f}s  "
                  f"{rec.get('model_calls', 0)} calls  {tools}{flag}", flush=True)
            if delay:
                await asyncio.sleep(delay)
    return {"meta": {"label": label, "when": datetime.now().isoformat(timespec="seconds"), "reps": reps,
                     "fingerprint": fingerprint()}, "runs": runs}


def report(results: dict, show: bool = False) -> int:
    runs = results["runs"]
    m = results["meta"]
    print(f"\n=== {m['label']}  ({m['when']}, {m['reps']} reps per case, model {m['fingerprint']['model']}) ===\n")
    by_case = {}
    for r in runs:
        by_case.setdefault(r["case"], []).append(r)
    for cid, rs in sorted(by_case.items()):
        scored = [r for r in rs if r["status"] != "infra_error"]
        passed = sum(r["status"] == "pass" for r in scored)
        flaky = " FLAKY" if 0 < passed < len(scored) else ""
        calls = sum(r.get("model_calls", 0) for r in scored) / max(len(scored), 1)
        secs = sum(r.get("seconds", 0) for r in scored) / max(len(scored), 1)
        infra = f"  ({len(rs) - len(scored)} infra)" if len(scored) < len(rs) else ""
        print(f"#{cid:<2} {rs[0]['name']:<36} {passed}/{len(scored)}{flaky:<6} {calls:4.1f} calls {secs:5.1f}s{infra}")
        if show:
            for r in scored:
                if r["status"] == "fail":
                    print(f"      rep {r['rep']}: {', '.join(hard_failures(r))}: {r['answer'][:200]!r}")
    scored = [r for r in runs if r["status"] != "infra_error"]
    total = sum(r["status"] == "pass" for r in scored)
    calls = sum(r.get("model_calls", 0) for r in scored) / max(len(scored), 1)
    tokens = sum(r.get("input_tokens", 0) + r.get("output_tokens", 0) for r in scored) / max(len(scored), 1)
    print(f"\nOverall: {total}/{len(scored)} runs passed every hard check; {calls:.1f} model calls and "
          f"{tokens:.0f} tokens per run on average")
    soft = Counter(n for r in scored for n in soft_failures(r))
    if soft:
        print("Soft checks that failed (wording; read the answers): " + ", ".join(f"{n} {k}x" for n, k in soft.most_common()))
    hard = Counter(n for r in scored for n in hard_failures(r))
    if hard:
        print("Hard checks that failed: " + ", ".join(f"{n} {k}x" for n, k in hard.most_common()))
    print("Note: with few repetitions, one run of difference is within noise.")
    return 0 if total == len(scored) else 1


def compare(a: dict, b: dict) -> None:
    print(f"A = {a['meta']['label']} ({a['meta']['when']})   B = {b['meta']['label']} ({b['meta']['when']})\n")
    fa, fb = a["meta"]["fingerprint"], b["meta"]["fingerprint"]
    changed = [k for k in sorted(set(fa) | set(fb)) if fa.get(k) != fb.get(k)]
    print("What differs: " + (", ".join(f"{k}: {fa.get(k)} -> {fb.get(k)}" for k in changed) or "nothing recorded") + "\n")

    def rate(results, cid):
        rs = [r for r in results["runs"] if r["case"] == cid and r["status"] != "infra_error"]
        return sum(r["status"] == "pass" for r in rs), len(rs), sum(r.get("model_calls", 0) for r in rs) / max(len(rs), 1)
    for cid in sorted({r["case"] for r in a["runs"]} | {r["case"] for r in b["runs"]}):
        pa, na, ca = rate(a, cid)
        pb, nb, cb = rate(b, cid)
        name = CASES_BY_ID[cid].name if cid in CASES_BY_ID else "?"
        arrow = "better" if nb and na and pb / nb > pa / na else "worse" if nb and na and pb / nb < pa / na else ""
        print(f"#{cid:<2} {name:<36} {pa}/{na} -> {pb}/{nb}   calls {ca:.1f} -> {cb:.1f}  {arrow}")


def main(argv=None) -> int:
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")
    p = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    p.add_argument("--reps", type=int, default=3)
    p.add_argument("--only", default="", help="comma-separated case ids, e.g. 5,10")
    p.add_argument("--label", default="run")
    p.add_argument("--delay", type=float, default=0, help="seconds between runs (eases rate limits)")
    p.add_argument("--retries", type=int, default=3)
    p.add_argument("--backoff", type=float, default=15)
    p.add_argument("--show", action="store_true", help="print the answers of failing runs")
    p.add_argument("--compare", nargs=2, metavar=("A.json", "B.json"))
    a = p.parse_args(argv)
    if a.compare:
        x, y = (json.loads(open(f, encoding="utf-8").read()) for f in a.compare)
        compare(x, y)
        return 0
    missing = config.missing_for_model()
    if missing:
        sys.exit(f"Set {', '.join(missing)} in .env first (the evals use the real model).")
    skills.registry()
    cases = [CASES_BY_ID[int(i)] for i in a.only.split(",") if i.strip()] if a.only else CASES
    print(f"{len(cases)} case(s) x {a.reps} reps against {config.GROQ_MODEL}, fake catalog. "
          f"Roughly {len(cases) * a.reps * 2} model calls.\n")
    started = time.monotonic()
    results = asyncio.run(run_suite(cases, a.reps, a.delay, a.retries, a.backoff, a.label))
    RESULTS_DIR.mkdir(exist_ok=True)
    path = RESULTS_DIR / f"{datetime.now():%Y%m%d_%H%M%S}_{a.label}.json"
    path.write_text(json.dumps(results, indent=2, default=str), encoding="utf-8")
    code = report(results, a.show)
    print(f"\nSaved: {path}  ({time.monotonic() - started:.0f}s)")
    return code


if __name__ == "__main__":
    sys.exit(main())
