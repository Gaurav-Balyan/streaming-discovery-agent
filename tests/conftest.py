import os
import sys
from pathlib import Path

# Phase 8: the tests use THEIR OWN identity settings (the test key, issuer and access.json), whatever .env holds for
# Azure (Entra issuer, audiences, access.azure.json). Set BEFORE discovery_agent.config is imported (tokens imports
# it): environment variables win over .env.
os.environ.update({"OIDC_ISSUER": "http://localhost:8080/realms/household", "DISCOVERY_AUDIENCE": "discovery-agent",
                   "ACCESS_FILE": "config/access.json", "OIDC_JWKS_URL": "", "DISCOVERY_PUBLIC_URL": "",
                   "DISCOVERY_HOST": "127.0.0.1", "TRACING": "", "APPLICATIONINSIGHTS_CONNECTION_STRING": ""})

import pytest  # noqa: E402
import tokens  # noqa: E402

FAKE = Path(__file__).resolve().parent / "fake_catalog_server.py"


@pytest.fixture
def catalog_mode(monkeypatch, tmp_path):
    """Point Agent B's catalog-mcp subprocess at the fake server in `mode`, with its own temp state."""
    from discovery_agent import config

    def use(mode: str):
        monkeypatch.setattr(config, "CATALOG_MCP_COMMAND", [sys.executable, str(FAKE), mode])
        monkeypatch.setenv("STATE_DIR", str(tmp_path / "state"))
        monkeypatch.setenv("CATALOG_BACKOFF", "0.01")
        monkeypatch.setenv("RAPIDAPI_KEY", "test-not-a-real-key")
    return use


@pytest.fixture(autouse=True)
def trusted_issuer(monkeypatch):
    """Agent B trusts the test key, uses the shipped access policy, and starts with a fresh rate limiter."""
    from discovery_agent import auth, config
    monkeypatch.setattr(auth, "_verifier", auth.TokenVerifier(config.AUDIENCE, config.OIDC_ISSUER,
                                                              key_for_token=lambda t: tokens.TRUSTED.public_key()))
    monkeypatch.setattr(auth, "_policy", None)
    monkeypatch.setattr(auth, "limiter", auth.RateLimiter())


@pytest.fixture(autouse=True)
def catalog_per_request(monkeypatch):
    """Unit tests start one catalog-mcp per request (the fake's mode changes from test to test). The kept,
    warm session (ADR-010, the default when the server runs) has its own tests in test_warm.py."""
    from discovery_agent import config
    monkeypatch.setattr(config, "CATALOG_SESSION", "per_request")
