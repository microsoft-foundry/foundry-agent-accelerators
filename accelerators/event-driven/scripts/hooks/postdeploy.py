"""azd postdeploy hook: wire the hosted agent's identity into the rest of the solution.

1. Read the deployed agent's instance identity (principal id) from the Foundry project.
2. Bootstrap its roles: Azure AI User on the Foundry account (model calls), Monitoring Metrics Publisher on
   Application Insights (Entra-authenticated trace export) and, for GROUNDING_MODE=foundry-iq, Search Index Data
   Reader on the search service. Each uses the deterministic name guid(scope, principal, role), the same name the
   Bicep/Terraform declares once AGENT_PRINCIPAL_ID is set, so the next `azd provision` adopts them.
3. Authorize it on the system-of-record API: AGENT_PRINCIPAL_IDS on the container app (agent roles only:
   Read, Route, Tickets.Write, RequestApproval, AutoResolve) and AGENT_PRINCIPAL_ID in the azd env so the next
   `azd provision` keeps it (the IaC then owns the env var and the role assignments). AGENT_NAME is synced in the
   same update, so a scenario switch needs no `azd provision`; the hook then waits for that revision to be ready.
4. Health-check the API, then invoke the agent's readiness probe until the new roles have propagated.

Idempotent; safe to re-run by hand: python scripts/hooks/postdeploy.py
"""

from __future__ import annotations

import json
import pathlib
import re
import sys
import time
import urllib.request

sys.path.insert(0, str(pathlib.Path(__file__).parent))
from _common import ROLE, azd_set, ensure_role, env, http, log, run, token  # noqa: E402


def agent_role_grants(e: dict[str, str], sub: str, rg: str) -> list[tuple[str, str]]:
    """(role id, scope) pairs the agent identity needs; scopes are the exact ids the IaC uses for guid() names."""
    base = f"/subscriptions/{sub}/resourceGroups/{rg}/providers"
    account = e.get("AZURE_AI_ACCOUNT_ID") or f"{base}/Microsoft.CognitiveServices/accounts/{e['AZURE_AI_ACCOUNT_NAME']}"
    grants = [(ROLE["azure_ai_user"], account)]
    if e.get("AZURE_APPLICATION_INSIGHTS_RESOURCE_ID"):
        grants.append((ROLE["monitoring_metrics_publisher"], e["AZURE_APPLICATION_INSIGHTS_RESOURCE_ID"]))
    if e.get("GROUNDING_MODE") == "foundry-iq" and e.get("SEARCH_ENDPOINT"):
        search_name = e["SEARCH_ENDPOINT"].split("//", 1)[1].split(".", 1)[0]
        grants.append((ROLE["search_index_reader"],
                       e.get("SEARCH_RESOURCE_ID") or f"{base}/Microsoft.Search/searchServices/{search_name}"))
    return grants


def agent_principal(endpoint: str, name: str) -> str:
    code, agent = http("GET", f"{endpoint}/agents/{name}?api-version=v1", token("https://ai.azure.com"), retries=6, delay=10)
    if code >= 300:
        raise SystemExit(f"[hook] could not read agent '{name}' ({code}): {agent}")
    ident = agent.get("instance_identity") or agent.get("versions", {}).get("latest", {}).get("instance_identity") or {}
    pid = ident.get("principal_id")
    if not pid:
        raise SystemExit(f"[hook] agent '{name}' has no instance_identity.principal_id yet; re-run this hook in a minute")
    return pid


def api_env_updates(current: dict[str, str], pid: str, name: str) -> list[str]:
    """Env vars the API container needs for the deployed agent: its principal (authorization) and its name
    (the actor label in audit events). Both change when a scenario switch deploys a differently named agent,
    and `azd deploy api` only replaces the image, so the hook keeps them in step."""
    wanted = {"AGENT_PRINCIPAL_IDS": pid, "AGENT_NAME": name}
    return [f"{k}={v}" for k, v in wanted.items() if current.get(k) != v]


def wait_for_revision(app: str, rg: str, attempts: int = 30, delay: int = 10) -> None:
    """Wait until the latest API revision is ready, so the readiness probe doesn't hit the old one."""
    for _ in range(attempts):
        latest, ready = (run("az", "containerapp", "show", "-n", app, "-g", rg, "--query",
                             "[properties.latestRevisionName, properties.latestReadyRevisionName]", "-o", "tsv",
                             check=False).split() + ["", ""])[:2]
        if latest and latest == ready:
            return
        time.sleep(delay)
    log(f"API revision {latest or '?'} not ready yet; the readiness probe will keep retrying")


def sync_api_agent(app: str, rg: str, pid: str, name: str) -> None:
    raw = run("az", "containerapp", "show", "-n", app, "-g", rg, "--query",
              "properties.template.containers[0].env", "-o", "json", check=False)
    current = {v["name"]: v.get("value") for v in json.loads(raw or "[]")}
    updates = api_env_updates(current, pid, name)
    if not updates:
        return
    run("az", "containerapp", "update", "-n", app, "-g", rg, "--set-env-vars", *updates, "-o", "none")
    log(f"updated the API ({app}) for agent '{name}': {', '.join(u.split('=')[0] for u in updates)}")
    wait_for_revision(app, rg)


def _probe_result(resp: dict) -> dict:
    """The agent returns its result as JSON in the response's output text."""
    for item in resp.get("output") or []:
        for part in item.get("content") or []:
            try:
                return json.loads(part.get("text") or "")
            except ValueError:
                continue
    return {}


def wait_until_ready(endpoint: str, name: str, attempts: int = 20, delay: int = 30) -> bool:
    """Invoke the agent with the readiness probe until the model role and API authorization have propagated.

    New role assignments take minutes to apply. Without this wait, the first real event can arrive before the agent
    can call its model or the API.
    """
    url = f"{endpoint}/agents/{name}/endpoint/protocols/openai/responses?api-version=v1"
    for attempt in range(1, attempts + 1):
        code, resp = http("POST", url, token("https://ai.azure.com"), {"input": "readiness-probe"}, retries=1)
        result = _probe_result(resp) if code < 300 else {}
        if result.get("outcome") == "ready":
            log("agent readiness probe: ready (model + API authorization verified)")
            return True
        log(f"agent not ready yet (attempt {attempt}/{attempts}, HTTP {code}): "
            f"{result.get('checks') or json.dumps(resp)[:200]}")
        time.sleep(delay)
    return False


def require_agent_ready(endpoint: str, name: str) -> None:
    if not wait_until_ready(endpoint, name):
        raise SystemExit("[hook] hosted agent readiness failed after retries; fix the reported model/API checks "
                         "and rerun `azd hooks run postdeploy` before sending traffic.")


def deployed_agent_name(e: dict[str, str]) -> str:
    """The agent azd just deployed: AGENT_NAME in the active pack's src/agent/scenario.py (azure.yaml must match it,
    tests/test_repo_invariants.py). The azd env value lags after `select_scenario.py` until the next provision."""
    text = (pathlib.Path(__file__).resolve().parents[2] / "src" / "agent" / "scenario.py").read_text(encoding="utf-8")
    m = re.search(r'^AGENT_NAME\s*=\s*"([^"]+)"', text, re.M)
    return m.group(1) if m else e.get("AGENT_NAME", "claims-triage")


def main() -> int:
    e = env()
    endpoint = e["AZURE_AI_PROJECT_ENDPOINT"].rstrip("/")
    name = deployed_agent_name(e)
    if e.get("AGENT_NAME") != name:
        azd_set("AGENT_NAME", name)
    rg, sub = e["AZURE_RESOURCE_GROUP"], e.get("AZURE_SUBSCRIPTION_ID") or run("az", "account", "show", "--query", "id", "-o", "tsv")
    pid = agent_principal(endpoint, name)
    log(f"agent '{name}' identity: {pid}")

    for role_id, scope in agent_role_grants(e, sub, rg):
        ensure_role(pid, role_id, scope)

    sync_api_agent(e["API_CONTAINER_APP_NAME"], rg, pid, name)
    if e.get("AGENT_PRINCIPAL_ID") != pid:
        azd_set("AGENT_PRINCIPAL_ID", pid)

    api = e.get("API_URL", "").rstrip("/")
    if api and e.get("PRIVATE_NETWORKING", "false").lower() != "true":
        try:
            with urllib.request.urlopen(f"{api}/healthz", timeout=30) as r:
                log(f"API health: {r.status}")
        except Exception as ex:  # noqa: BLE001 - informational only
            log(f"API health check did not pass yet ({ex}); the new revision may still be starting")

    if e.get("PRIVATE_NETWORKING", "false").lower() != "true":
        require_agent_ready(endpoint, name)

    print("""
Deployed. Next steps:
  python src/console/server.py                 # operator console at http://localhost:8770
  python scripts/e2e.py --scenarios s1_glass_clean   # one live end-to-end run
  python evals/run_evals.py --live              # quality gate against the deployed agent
Docs: docs/deployment.md, docs/operations.md, docs/adapt-to-your-scenario.md
""")
    return 0


if __name__ == "__main__":
    sys.exit(main())
