"""Clean up Foundry data-plane objects before destroying a dedicated deployment."""

from __future__ import annotations

import json
import re
import sys
from urllib.error import URLError
from urllib.parse import quote

from _common import env, http, log, run, token

API = "api-version=v1"
KINDS = (("routines", ""), ("agents", "&force=true"), ("toolboxes", ""))


def deployment_project(values: dict[str, str]) -> str | None:
    name = values.get("AZURE_ENV_NAME", "")
    group = values.get("AZURE_RESOURCE_GROUP", "")
    subscription = values.get("AZURE_SUBSCRIPTION_ID", "")
    if values.get("EXISTING_RESOURCE_GROUP") or not name or group.lower() != f"rg-{name}".lower() or not subscription:
        return None

    normalized = re.escape(name.lower().replace("_", "-"))
    project = values.get("AZURE_AI_PROJECT_ENDPOINT", "").rstrip("/")
    match = re.fullmatch(
        rf"https://(ai-{normalized}-[a-z0-9]{{6}})\.services\.ai\.azure\.com/api/projects/(proj-{normalized})", project
    )
    if not match:
        return None

    tags = json.loads(run("az", "group", "show", "--name", group, "--subscription", subscription,
                          "--query", "tags", "-o", "json"))
    if (tags or {}).get("azd-env-name") != name:
        return None
    account, project_name = match.groups()
    project_id = (f"/subscriptions/{subscription}/resourceGroups/{group}/providers/"
                  f"Microsoft.CognitiveServices/accounts/{account}/projects/{project_name}")
    tags = json.loads(run("az", "resource", "show", "--ids", project_id, "--query", "tags", "-o", "json"))
    return project if (tags or {}).get("azd-env-name") == name else None


def confirmed(values: dict[str, str], project: str) -> bool:
    # azd's own teardown confirmation runs after this hook.
    name = values["AZURE_ENV_NAME"]
    if values.get("AZD_CONFIRM_FOUNDRY_CLEANUP") == name:
        return True
    if not sys.stdin.isatty():
        return False
    try:
        return input(
            f"Full teardown only: delete all routines, agents (including active sessions), and toolboxes in "
            f"{project} before Azure resource deletion? Type '{name}' to confirm, or press Enter to skip: "
        ) == name
    except EOFError:
        return False


def listed(project: str, tok: str, kind: str) -> list[str]:
    names = []
    cursors = set()
    query = API
    while True:
        code, body = http("GET", f"{project}/{kind}?{query}", tok)
        if code != 200:
            log(f"could not list {kind} (HTTP {code})")
            return names
        items = body.get("data") or body.get("value") or []
        names.extend(item["name"] for item in items if isinstance(item, dict) and item.get("name"))
        cursor = body.get("continuationToken")
        if body.get("has_more"):
            cursor = body.get("last_id") or (items[-1].get("id") if items else None)
        if not cursor or cursor in cursors:
            if cursor or body.get("has_more"):
                log(f"could not finish listing {kind}: missing or repeated continuation cursor")
            return names
        cursors.add(cursor)
        query = f"{API}&after={quote(cursor, safe='')}"


def known_names(values: dict[str, str]) -> dict[str, list[str]]:
    # Same names postprovision.py creates, so cleanup still works when listing fails.
    agent = values.get("AGENT_NAME") or "claims-triage"
    return {
        "routines": [values.get("ROUTINE_NAME") or "rt-triage"],
        "agents": [values.get("AGENT_NAME", "")],
        "toolboxes": [values.get("REMINDER_TOOLBOX_NAME") or f"tb-{agent}-reminder",
                      values.get("KNOWLEDGE_TOOLBOX_NAME") or f"tb-{agent}-knowledge"],
    }


def cleanup(project: str, tok: str, values: dict[str, str]) -> None:
    known = known_names(values)
    for kind, query in KINDS:
        names = listed(project, tok, kind)
        names.extend(name for name in known.get(kind, []) if name)
        for name in dict.fromkeys(names):
            code, _ = http("DELETE", f"{project}/{kind}/{quote(name, safe='')}?{API}{query}", tok)
            if 200 <= code < 300:
                log(f"deleted {kind[:-1]} {name}")
            elif code != 404:
                log(f"could not delete {kind[:-1]} {name} (HTTP {code})")


def main() -> None:
    values = env()
    project = deployment_project(values)
    if not project:
        log("skipping Foundry cleanup: no verified template-owned project in a dedicated resource group")
        return
    if not confirmed(values, project):
        log("skipping Foundry cleanup: not confirmed; same-name redeploy may require manual cleanup")
        return
    cleanup(project, token("https://ai.azure.com"), values)


if __name__ == "__main__":
    try:
        main()
    except (RuntimeError, ValueError, URLError, TimeoutError) as exc:
        sys.exit(f"[hook] Foundry cleanup incomplete: {exc}")
