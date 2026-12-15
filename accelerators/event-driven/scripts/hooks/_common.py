"""Shared helpers for the azd hooks: stdlib only (no pip install needed), Azure access through the `az` CLI."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import time
import urllib.error
import urllib.request
import uuid

ROLE = {
    "azure_ai_user": "53ca6127-db72-4b80-b1b0-d745d6d5456d",
    "search_index_reader": "1407120a-92aa-4202-b7e9-c0e197c71c8f",
    "monitoring_metrics_publisher": "3913510d-42f4-4e42-8a64-420c390055eb",
}

# Namespace ARM uses for guid(): uuid5(ns, '-'.join(args)) == Bicep guid(...) == Terraform uuidv5(ns, ...).
ARM_GUID_NAMESPACE = uuid.UUID("11fb06fb-712d-4ddd-98c7-e71bbd588830")


def log(msg: str) -> None:
    print(f"[hook] {msg}", flush=True)


def _exe(name: str) -> str:
    path = shutil.which(name)
    if not path:
        sys.exit(f"[hook] '{name}' not found on PATH")
    return path


def run(*args: str, check: bool = True) -> str:
    out = subprocess.run([_exe(args[0]), *args[1:]], capture_output=True, text=True)
    if check and out.returncode != 0:
        raise RuntimeError(f"{' '.join(args[:4])} ... failed: {out.stderr.strip()[:800]}")
    return out.stdout.strip()


def env() -> dict[str, str]:
    """azd exports env values to hooks; fall back to `azd env get-values` when run by hand."""
    values = dict(os.environ)
    if "AZURE_AI_PROJECT_ENDPOINT" not in values:
        name = values.get("AZURE_ENV_NAME")
        args = ("--environment", name) if name else ()
        for line in run("azd", "env", "get-values", *args).splitlines():
            if "=" in line:
                k, v = line.split("=", 1)
                values.setdefault(k, v.strip().strip('"'))
    return values


def token(resource: str) -> str:
    return json.loads(run("az", "account", "get-access-token", "--resource", resource, "-o", "json"))["accessToken"]


def http(method: str, url: str, tok: str, body: dict | None = None, retries: int = 1, delay: int = 20) -> tuple[int, dict]:
    """JSON request; retries 401/403/404/5xx (RBAC propagation, eventual consistency)."""
    data = json.dumps(body).encode() if body is not None else None
    for attempt in range(1, retries + 1):
        req = urllib.request.Request(url, data=data, method=method, headers={
            "Authorization": f"Bearer {tok}", "Content-Type": "application/json", "Prefer": "return=minimal"})
        try:
            with urllib.request.urlopen(req, timeout=60) as r:
                raw = r.read()
                return r.status, (json.loads(raw) if raw else {})
        except urllib.error.HTTPError as e:
            text = e.read().decode(errors="replace")[:600]
            if attempt < retries and e.code in (401, 403, 404, 429, 500, 502, 503):
                log(f"{method} {url.split('?')[0]} -> {e.code}, retrying in {delay}s ({attempt}/{retries})")
                time.sleep(delay)
                continue
            try:
                return e.code, json.loads(text)
            except ValueError:
                return e.code, {"error": text}
    return 0, {}


def arm_guid(*parts: str) -> str:
    """Python equivalent of the ARM/Bicep guid() function."""
    return str(uuid.uuid5(ARM_GUID_NAMESPACE, "-".join(parts)))


def ensure_role(principal_id: str, role_id: str, scope: str) -> None:
    """Grant a service principal a role with the same assignment name the IaC declares: guid(scope, principal, role).

    The hosted agent identity only exists after `azd deploy`, so this hook bootstraps its roles; every later
    provision declares the identical assignment in Bicep/Terraform (keyed on AGENT_PRINCIPAL_ID) instead of failing
    with RoleAssignmentExists. `scope` must be the exact resource id string the IaC uses (take it from azd outputs).
    An older assignment for the same principal/role/scope under a random name is replaced.
    """
    name = arm_guid(scope, principal_id, role_id)
    listed = run("az", "role", "assignment", "list", "--assignee", principal_id, "--scope", scope, "--role", role_id,
                 "--query", "[].{id:id, name:name, scope:scope}", "-o", "json", check=False)
    for item in json.loads(listed or "[]"):
        if item.get("scope", "").lower() != scope.lower():
            continue  # inherited from a parent scope; not ours to manage
        if item.get("name") == name:
            return
        run("az", "role", "assignment", "delete", "--ids", item["id"], "-o", "none")
        log(f"replacing role assignment {item['name']} with deterministic name {name}")
    # Same name, principal, role and scope is an idempotent PUT, so a lagging list (e.g. right after an IaC apply)
    # only re-asserts the assignment.
    run("az", "role", "assignment", "create", "--name", name, "--assignee-object-id", principal_id,
        "--assignee-principal-type", "ServicePrincipal", "--role", role_id, "--scope", scope, "-o", "none")
    log(f"ensured role {role_id} for {principal_id} on {scope.split('/providers/')[-1]} as {name}")


def azd_set(key: str, value: str) -> None:
    name = os.environ.get("AZURE_ENV_NAME")
    args = ("--environment", name) if name else ()
    run("azd", "env", "set", key, value, *args)
