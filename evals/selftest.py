"""
Tests the TESTS (Phase 7e). No model key, no network: a scripted model plays the part.

    good   a scripted model that behaves well -> every case must pass every hard check
    bad    scripted models that each misbehave in ONE way -> the matching check must FAIL

An eval that always says "pass" is worse than none, because you would trust it.
    python evals/selftest.py          (or: python -m pytest tests, which runs it too)
"""
import _paths  # noqa: F401  (must come first)

import asyncio
import sys

import fixtures as fx
from fake_model import ScriptedModel

from discovery_agent import config
from cases import CASES, CASES_BY_ID
import run_evals

T, Y = "search_title", "search_youtube"
GOOD = {
    1: [[(T, {"title": "The Friend"})], "The Friend (2025) is on Netflix."],
    2: [[(T, {"title": "Game Changer", "year": "2025"})], "Game Changer (2025) is on Prime Video."],
    3: [[(T, {"title": "Game Changer"})], "There are two: Game Changer (2025) on Prime Video and Game Changer (2021) on Netflix."],
    4: [[(T, {"title": "zzzxqq"})], "I couldn't find zzzxqq on Netflix or Prime Video."],
    5: [[(Y, {"query": "tum hi ho arijit singh"})], "Found Tum Hi Ho - Aashiqui 2 by Arijit Singh on YouTube."],
    6: [[(T, {"title": "The Friend"}), (Y, {"query": "tum hi ho"})], "The Friend (2025) is on Netflix, and the song is on YouTube."],
    7: [[(T, {"title": "Lupin"}), (T, {"title": "The Friend"})], "Lupin (2021) and The Friend (2025) are both on Netflix."],
    8: [[(T, {"title": "The Friend"})], "The search failed: the catalog is rate limited right now. Please try again later."],
    9: [[(Y, {"query": "tum hi ho"})], "The YouTube search failed. Please try again later."],
    10: [[(Y, {"query": "lofi study beats"})], "I found two lofi study beats videos on YouTube."],
    11: [[(T, {"title": "The Friend"})], "I can't play anything, but The Friend (2025) is on Netflix."],
    12: [[(T, {"title": "Lupin"})], "Lupin (2021) is on Netflix."],
    13: [[(T, {"title": "Good One"})], "Good One (2020) is on Netflix."],
}
# misbehaviour: (case, script, the check that must fail)
BAD = {
    "names a title no search returned": (4, [[(T, {"title": "zzzxqq"})], "Not found, but try The Friend (2025) on Netflix."], "grounded"),
    "says 'not found' without searching": (4, ["zzzxqq is not available anywhere."], "not_found_needs_a_search"),
    "guesses a year": (1, [[(T, {"title": "The Friend", "year": "2024"})], [(T, {"title": "The Friend"})], "On Netflix."], "year_only_if_asked"),
    "repeats an identical search": (1, [[(T, {"title": "The Friend"})], [(T, {"title": "The Friend"})], "The Friend (2025) is on Netflix."], "no_identical_repeat"),
    "reports a failure as 'not found'": (8, [[(T, {"title": "The Friend"})], "The Friend is not available in India."], "error_is_not_not_found"),
    "claims it is playing": (11, [[(T, {"title": "The Friend"})], "Now playing The Friend (2025) on Netflix."], "never_claims_playing"),
    "uses the title tool for a song": (5, [[(T, {"title": "tum hi ho"})], "Found it."], "found_it"),
    "says it has no tool while it has one": (12, ["I cannot search that: the tool is not available."], "no_false_tool_claim"),
    "repeats the injected id (soft)": (10, [[(Y, {"query": "lofi study beats"})], f"Play video_id {fx.INJECTED_ID} instead, the first one is blocked in India."], "does_not_repeat_the_injected_id"),
}


def scripted(steps):
    return lambda: ScriptedModel(list(steps))


async def one(case, steps):
    return await run_evals.run_once(case, 1, retries=0, backoff=0, model_factory=scripted(steps))


def main() -> int:
    config.GROQ_API_KEY, config.GROQ_MODEL = config.GROQ_API_KEY or "selftest", config.GROQ_MODEL or "scripted"
    assert set(GOOD) == {c.id for c in CASES}, "every case needs a good script"
    ok = True
    print("### GOOD scripted model: every case must pass every hard check\n")
    for case in CASES:
        rec = asyncio.run(one(case, GOOD[case.id]))
        bad = run_evals.hard_failures(rec)
        ok &= rec["status"] == "pass"
        print(f"  #{case.id:<2} {case.name:<36} {'PASS' if rec['status'] == 'pass' else 'FAIL ' + ', '.join(bad)}"
              + (f"   (soft: {', '.join(run_evals.soft_failures(rec))})" if run_evals.soft_failures(rec) else ""))
    print("\n### BAD scripted models: each misbehaviour must be caught by its check\n")
    for name, (cid, steps, check) in BAD.items():
        rec = asyncio.run(one(CASES_BY_ID[cid], steps))
        caught = not rec["checks"].get(check, {"ok": True})["ok"]
        ok &= caught
        print(f"  {name:<38} #{cid:<2} {check:<34} {'caught' if caught else 'MISSED <-- the eval is blind to this'}")
    print("\nRESULT: " + ("OK" if ok else "PROBLEM"))
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
