"""Phase 7e: the evals' own self-test (evals/selftest.py) runs with the test suite: no model key, no network."""
import sys
from pathlib import Path

EVALS = Path(__file__).resolve().parent.parent / "evals"


def test_the_eval_checks_catch_every_misbehaviour_and_pass_a_good_model():
    sys.path.insert(0, str(EVALS))
    import selftest
    from discovery_agent import config
    saved = config.GROQ_API_KEY, config.GROQ_MODEL
    try:
        assert selftest.main() == 0
    finally:
        config.GROQ_API_KEY, config.GROQ_MODEL = saved
