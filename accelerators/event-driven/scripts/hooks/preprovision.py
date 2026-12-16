"""Clear stale deploy state after teardown, then prepare the egress policy reference."""

from __future__ import annotations

import json

import egress_policy
from _common import azd_set, env, log, run

DEPLOY_STATE = ("SERVICE_API_IMAGE_NAME", "AGENT_PRINCIPAL_ID")


def api_has_ready_revision(values: dict[str, str]) -> bool | None:
    """Check the current environment's API; return None if its state can't be determined."""
    subscription = values.get("AZURE_SUBSCRIPTION_ID")
    name = values.get("AZURE_ENV_NAME")
    if not subscription or not name:
        log("missing subscription or environment name; keeping deploy state")
        return None
    group = values.get("EXISTING_RESOURCE_GROUP") or f"rg-{name}"
    scope = f"/subscriptions/{subscription}/resourceGroups/{group}/".lower()
    try:
        apps = json.loads(run("az", "resource", "list", "--resource-type", "Microsoft.App/containerApps",
                              "--subscription", subscription, "--query", "[].{id:id,tags:tags}", "-o", "json"))
        ids = [app["id"] for app in apps if app["id"].lower().startswith(scope)
               and (app.get("tags") or {}).get("azd-service-name") == "api"
               and (app.get("tags") or {}).get("azd-env-name") == name]
        if not ids:
            return False
        if len(ids) != 1:
            log("multiple API Container Apps match this environment; keeping deploy state")
            return None
        return bool(run("az", "resource", "show", "--ids", ids[0], "--query",
                        "properties.latestReadyRevisionName", "-o", "tsv"))
    except (RuntimeError, ValueError) as exc:
        log(f"could not check the API Container App; keeping deploy state ({exc})")
        return None


def main() -> None:
    values = env()
    recorded = [key for key in DEPLOY_STATE if values.get(key, "").strip()]
    if recorded and api_has_ready_revision(values) is False:
        log(f"no ready API revision in this environment; clearing {', '.join(recorded)}")
        for key in recorded:
            azd_set(key, "")
            values[key] = ""
    egress_policy.write(values, allow_missing=True)


if __name__ == "__main__":
    main()
