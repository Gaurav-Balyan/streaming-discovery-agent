"""
Phase 7b: the fake-catalog switch for system tests needs BOTH DISCOVERY_TEST_MODE=1 and CATALOG_FAKE,
so a stray CATALOG_FAKE in a real .env cannot swap the real catalog for a fake one.
(Checked in a fresh process: config is read once, at import.)
"""
import json
import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def command_with(**env) -> list:
    clean = {k: v for k, v in os.environ.items() if k not in ("DISCOVERY_TEST_MODE", "CATALOG_FAKE")}
    out = subprocess.run([sys.executable, "-c", "import json; from discovery_agent import config; "
                          "print(json.dumps([config.CATALOG_FAKE, config.CATALOG_MCP_COMMAND[1:]]))"],
                         cwd=ROOT, env={**clean, **env}, capture_output=True, text=True, check=True)
    return json.loads(out.stdout)


def test_the_real_catalog_by_default():
    assert command_with() == ["", ["-m", "discovery_agent.catalog.mcp_server"]]


def test_catalog_fake_alone_does_nothing():
    assert command_with(CATALOG_FAKE="ok") == ["", ["-m", "discovery_agent.catalog.mcp_server"]]


def test_both_switches_use_the_fake_catalog():
    fake, cmd = command_with(DISCOVERY_TEST_MODE="1", CATALOG_FAKE="rate_limited")
    assert fake == "rate_limited" and cmd[0].endswith("fake_catalog_server.py") and cmd[1] == "rate_limited"
