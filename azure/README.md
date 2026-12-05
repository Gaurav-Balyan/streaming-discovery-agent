# Agent B in Azure (Phase 8)

Infrastructure as reviewable scripts. Each one prints every change and waits for a "y" before making it.

| Script | What | Phase |
|---|---|---|
| `setup-entra.ps1` | Microsoft Entra ID: the API `discovery-agent` (app role `Discovery.Call`, v2 tokens, assignment required) and the caller `concierge-agent` (a client secret, granted the role) | 8c |
| `deploy-agent-b.ps1 -ImageTag <commit>` | Resource group, Container Apps environment (no Log Analytics), the app `discovery-agent` (ghcr.io image, min 0 / max 1 replica, secrets), a $3 monthly budget with e-mail alerts; updates the app to a new image on re-runs | 8d |
| `setup-monitoring.ps1` | Log Analytics workspace (daily cap 0.1 GB) and Application Insights `appi-streamwise`; prints the connection string for Agent A. Then re-run `deploy-agent-b.ps1`: it finds Application Insights and sets `TRACING=azure` | 8e |

Needs the Azure CLI (`az`), signed in to the tenant of your subscription: `az login`.
IDs are not secrets; the client secret is printed ONCE, for Agent A's `.env` at home, and stored nowhere else.
