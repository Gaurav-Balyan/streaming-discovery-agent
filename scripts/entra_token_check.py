"""
Phase 8c check: get a REAL token from Microsoft Entra ID as Agent A would (client credentials), then run it
through Agent B's own checks (auth.TokenVerifier + config/access.azure.json), as Agent B in Azure will.

    python scripts/entra_token_check.py <tenant id> <discovery-agent app id> <concierge-agent app id>

The client secret is typed into a hidden prompt (never an argument, never printed). The token itself is never
printed: only its non-secret claims (issuer, audience, caller, roles, version, lifetime).
"""
import getpass
import os
import sys
import time

import httpx
import jwt

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))


def main() -> int:
    if len(sys.argv) != 4:
        print(__doc__)
        return 2
    tenant, api_id, caller_id = sys.argv[1:]
    issuer = f"https://login.microsoftonline.com/{tenant}/v2.0"
    doc = httpx.get(f"{issuer}/.well-known/openid-configuration", timeout=10).json()
    uri = input("discovery-agent's App ID URI (Enter = api://discovery-agent): ").strip() or "api://discovery-agent"
    secret = getpass.getpass("concierge-agent client secret (hidden): ")
    r = httpx.post(doc["token_endpoint"], timeout=10, data={
        "grant_type": "client_credentials", "client_id": caller_id, "client_secret": secret,
        "scope": f"{uri}/.default"})
    if r.status_code != 200:
        body = r.json()
        print(f"Entra refused: HTTP {r.status_code} {body.get('error')}: {body.get('error_description', '')[:300]}")
        return 1
    token = r.json()["access_token"]
    claims = jwt.decode(token, options={"verify_signature": False})
    print("token claims (no secrets):")
    for k in ("iss", "aud", "azp", "roles", "ver", "tid"):
        print(f"  {k:6} {claims.get(k)}")
    print(f"  valid  {int(claims['exp'] - time.time())} s more")

    # Agent B's own checks, configured as in Azure
    os.environ["CONCIERGE_AGENT_CLIENT_ID"] = caller_id
    from discovery_agent import auth, config
    verifier = auth.TokenVerifier([api_id, uri], issuer)                 # keys via Entra's discovery document
    policy = auth.load_policy(config.BASE_DIR / "config" / "access.azure.json")
    caller = verifier.verify(token)
    name = policy.client_ids.get(caller.client)
    ok = name is not None and policy.required_scope in caller.scopes
    print(f"Agent B's check: signature, issuer, audience OK; caller {caller.client} -> {name}; "
          f"role {policy.required_scope}: {'present' if policy.required_scope in caller.scopes else 'MISSING'}")
    print("RESULT: Agent B would ACCEPT this token" if ok else "RESULT: Agent B would REFUSE this token")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
