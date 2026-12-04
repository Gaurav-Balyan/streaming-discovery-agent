"""
Phase 8a: Agent B accepts tokens from any OpenID Connect issuer: Keycloak at home, Microsoft Entra ID in Azure.

Entra-shaped tokens are made here with the test key (no Entra needed): a v2 issuer with a tenant id, the API's
client id as audience, the app role in "roles" (what Entra puts in a client-credentials token), and the caller's
Entra application id (a GUID) in "azp". The access file config/access.azure.json maps that GUID to the caller's
name, read from CONCIERGE_AGENT_CLIENT_ID at start.
"""
import json
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

import jwt
import pytest
from cryptography.hazmat.primitives import serialization

import tokens
from discovery_agent import auth, config

TENANT = "11111111-2222-3333-4444-555555555555"
ENTRA = f"https://login.microsoftonline.com/{TENANT}/v2.0"
API_ID = "aaaaaaaa-0000-0000-0000-00000000000b"        # the discovery-agent app registration's client id
CALLER_ID = "cccccccc-0000-0000-0000-00000000000a"     # the concierge-agent app registration's client id


def entra_token(drop=(), **overrides) -> str:
    """Entra puts no "scope" in a client-credentials token; a test may add one back, or drop more."""
    claims = {"iss": ENTRA, "aud": API_ID, "azp": CALLER_ID, "roles": ["Discovery.Call"], "scope": None,
              "sub": "dddddddd-0000-0000-0000-000000000001", "tid": TENANT, "ver": "2.0"}
    claims.update(overrides)
    gone = [k for k, v in claims.items() if v is None] + list(drop)
    return tokens.issue(drop=gone, **{k: v for k, v in claims.items() if v is not None})


@pytest.fixture
def azure(monkeypatch):
    """Agent B configured as in Azure: Entra issuer, the API's client id as audience, access.azure.json."""
    monkeypatch.setenv("CONCIERGE_AGENT_CLIENT_ID", CALLER_ID)
    monkeypatch.setattr(auth, "_verifier", auth.TokenVerifier([API_ID, "api://discovery-agent"], ENTRA,
                                                              key_for_token=lambda t: tokens.TRUSTED.public_key()))
    monkeypatch.setattr(auth, "_policy", auth.load_policy(config.BASE_DIR / "config" / "access.azure.json"))


async def _check(token):
    scope = {"type": "http", "method": "POST", "path": "/",
             "headers": [(b"authorization", f"Bearer {token}".encode())]}
    response, caller = await auth.AuthMiddleware(None)._check(scope)
    return (response.status_code, json.loads(response.body)["error"]) if response else (200, caller)


def check(token):
    import asyncio
    return asyncio.run(_check(token))


# ---------------------------------------------------------------- Entra tokens
def test_an_entra_client_credentials_token_is_accepted_as_the_named_caller(azure):
    status, caller = check(entra_token())
    assert status == 200
    assert caller.client == "concierge-agent"           # the NAME, not the GUID: logs and policy use the name
    assert "Discovery.Call" in caller.scopes


def test_the_app_id_uri_audience_is_accepted_too(azure):
    assert check(entra_token(aud="api://discovery-agent"))[0] == 200


def test_entra_refusals(azure):
    assert check(entra_token(roles=[])) == (403, "MISSING_SCOPE")                       # not granted the role
    assert check(entra_token(roles=["Other.Role"])) == (403, "MISSING_SCOPE")
    assert check(entra_token(azp="eeeeeeee-0000-0000-0000-00000000000e")) == (403, "CALLER_NOT_ALLOWED")
    other_tenant = "https://login.microsoftonline.com/99999999-9999-9999-9999-999999999999/v2.0"
    assert check(entra_token(iss=other_tenant)) == (401, "WRONG_ISSUER")
    assert check(entra_token(aud="some-other-api")) == (401, "WRONG_AUDIENCE")
    # A v1 token (another issuer; appid instead of azp) is refused by the issuer check.
    v1 = entra_token(iss=f"https://sts.windows.net/{TENANT}/", ver="1.0", appid=CALLER_ID, drop=("azp",))
    assert check(v1) == (401, "WRONG_ISSUER")


def test_a_role_in_a_keycloak_shaped_token_counts_but_a_scope_still_does(azure):
    # The permission may come as scope / scp / roles: each alone is enough.
    assert check(entra_token(roles=None, scp="Discovery.Call"))[0] == 200
    assert check(entra_token(roles=None, scope="Discovery.Call"))[0] == 200


def test_access_azure_json_fails_closed_without_the_client_id(monkeypatch):
    monkeypatch.delenv("CONCIERGE_AGENT_CLIENT_ID", raising=False)
    with pytest.raises(auth.AccessConfigError, match="CONCIERGE_AGENT_CLIENT_ID is not set"):
        auth.load_policy(config.BASE_DIR / "config" / "access.azure.json")


def test_access_json_rejects_both_client_id_and_client_id_env(tmp_path):
    raw = json.loads((config.BASE_DIR / "config" / "access.json").read_text(encoding="utf-8"))
    raw["callers"]["concierge-agent"].update(client_id="x", client_id_env="X_ID")
    path = tmp_path / "access.json"
    path.write_text(json.dumps(raw), encoding="utf-8")
    with pytest.raises(auth.AccessConfigError):
        auth.load_policy(path)


def test_the_keycloak_access_file_still_maps_names_to_themselves():
    pol = auth.load_policy()
    assert pol.client_ids == {"concierge-agent": "concierge-agent"}


# ---------------------------------------------------------------- keys from the discovery document
class Issuer:
    """A tiny OpenID Connect issuer on 127.0.0.1: a discovery document and a JWKS with the test key."""

    def __init__(self, names_issuer=None, jwks_path="/keys"):
        pub = tokens.TRUSTED.public_key()
        jwk = json.loads(jwt.algorithms.RSAAlgorithm.to_jwk(pub))
        jwk.update(kid="test", use="sig", alg="RS256")
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                if self.path.endswith("/.well-known/openid-configuration"):
                    body = {"issuer": names_issuer or outer.url, "jwks_uri": outer.base + jwks_path}
                elif self.path == "/keys":
                    body = {"keys": [jwk]}
                else:
                    self.send_response(404)
                    self.end_headers()
                    return
                data = json.dumps(body).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(data)

            def log_message(self, *a):
                pass

        self.server = HTTPServer(("127.0.0.1", 0), Handler)
        self.base = f"http://127.0.0.1:{self.server.server_port}"
        self.url = self.base + "/realms/household"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def close(self):
        self.server.shutdown()


def signed(issuer_url):
    """A Keycloak-shaped token from `issuer_url`, with the key id the test issuer publishes."""
    claims = jwt.decode(tokens.issue(iss=issuer_url), options={"verify_signature": False})
    return jwt.encode(claims, tokens.TRUSTED, algorithm="RS256", headers={"kid": "test"})


def test_keys_are_found_through_the_discovery_document():
    issuer = Issuer()
    try:
        caller = auth.TokenVerifier(config.AUDIENCE, issuer.url).verify(signed(issuer.url))
        assert caller.client == "concierge-agent"
    finally:
        issuer.close()


def test_a_discovery_document_for_another_issuer_is_refused_as_unreachable():
    issuer = Issuer(names_issuer="https://evil.example/realms/household")
    try:
        with pytest.raises(jwt.PyJWKClientConnectionError, match="another issuer"):
            auth.TokenVerifier(config.AUDIENCE, issuer.url).verify(signed(issuer.url))
    finally:
        issuer.close()


def test_an_unreachable_issuer_is_a_connection_error_and_is_tried_again(monkeypatch):
    calls = []

    def nothing(url, timeout):
        calls.append(url)
        raise OSError("connection refused")
    monkeypatch.setattr(auth.urllib.request, "urlopen", nothing)
    v = auth.TokenVerifier(config.AUDIENCE, ENTRA)
    for _ in range(2):
        with pytest.raises(jwt.PyJWKClientConnectionError):
            v.verify(entra_token())
    assert calls == [f"{ENTRA}/.well-known/openid-configuration"] * 2     # not cached as a failure


def test_a_plain_http_key_address_is_refused_for_a_remote_issuer(monkeypatch):
    class Doc:
        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def read(self):
            return json.dumps({"issuer": ENTRA, "jwks_uri": "http://login.microsoftonline.com/keys"}).encode()
    monkeypatch.setattr(auth.urllib.request, "urlopen", lambda url, timeout: Doc())
    with pytest.raises(jwt.PyJWKClientConnectionError, match="unusable jwks_uri"):
        auth.discover_jwks_uri(ENTRA)


def test_a_configured_key_address_skips_discovery_and_must_be_safe():
    issuer = Issuer()
    try:
        # the token says issuer X; the keys come from where OIDC_JWKS_URL says (a local container test)
        v = auth.TokenVerifier(config.AUDIENCE, "http://localhost:8080/realms/household", jwks_uri=issuer.base + "/keys")
        assert v.verify(signed("http://localhost:8080/realms/household")).client == "concierge-agent"
    finally:
        issuer.close()
    for bad in ("http://keys.example/certs", "ftp://localhost/keys"):
        with pytest.raises(SystemExit, match="OIDC_JWKS_URL"):
            auth.TokenVerifier(config.AUDIENCE, ENTRA, jwks_uri=bad)
    assert auth.configured_jwks_uri("http://host.docker.internal:8080/realms/household/protocol/openid-connect/certs")
