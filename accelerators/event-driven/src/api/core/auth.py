"""Shared caller authentication + app-role authorization for system-of-record APIs.

Two supported options (docs/options.md, "API authorization"):

* ``principal-map`` (default, zero app registrations): validate a real Entra token for the Foundry
  audience (``https://ai.azure.com``) and map the caller's object id (``oid``) to roles. The map is
  built from infra-controlled container settings (``AGENT_PRINCIPAL_IDS``, ``ADMIN_PRINCIPAL_IDS``,
  ``ROLE_MAP_B64``), never from anything the agent can write.
* ``app-roles`` (recommended for production): register an Entra app that exposes the app roles in
  ``ALL_ROLES``, set ``API_AUDIENCES`` to its application id URI, and the token's ``roles`` claim is used.

Both modes can be active at once: roles from the token and the principal map are merged.
"""

from __future__ import annotations

import base64
import json
import os
from dataclasses import dataclass, field

import jwt
from fastapi import Depends, HTTPException, Request

import rules

WIRE = rules.WIRE
ROLE_NAMES = WIRE["roles"]
ALL_ROLES = list(ROLE_NAMES.values())
# Least privilege for the agent identity: it can read (including personal details it needs to triage), propose and
# record, but never approve or administer.
AGENT_ROLES = [ROLE_NAMES[k] for k in ("read", "read_personal", "route", "ticket_write", "request_approval",
                                       "auto_resolve")]
# The API's own managed identity (dispatcher, sweeper) and the demo console's intake path.
SERVICE_ROLES = [ROLE_NAMES[k] for k in ("read", "submit")]

TENANT = os.getenv("AZURE_TENANT_ID", "")
AUDIENCES = [a.strip() for a in os.getenv("API_AUDIENCES", "https://ai.azure.com,https://ai.azure.com/").split(",") if a.strip()]
ISSUERS = [f"https://sts.windows.net/{TENANT}/", f"https://login.microsoftonline.com/{TENANT}/v2.0"]
_jwks = jwt.PyJWKClient("https://login.microsoftonline.com/common/discovery/v2.0/keys", cache_keys=True)

AUTH_DISABLED = os.getenv("AUTH_DISABLED") == "1"
if AUTH_DISABLED and os.getenv("CONTAINER_APP_NAME"):
    # Never allow the local-dev bypass in a cloud deployment, whatever the configuration says.
    raise RuntimeError("AUTH_DISABLED=1 is refused when running in Azure Container Apps")


def _ids(var: str) -> list[str]:
    return [x.strip() for x in os.getenv(var, "").replace(";", ",").split(",") if x.strip()]


def load_role_map() -> dict[str, dict]:
    """{"<oid>": {"name": ..., "kind": "agent"|"user"|"service", "roles": [...]}}"""
    role_map: dict[str, dict] = {}
    for oid in _ids("ADMIN_PRINCIPAL_IDS"):
        role_map[oid] = {"name": "operator", "kind": "user", "roles": ALL_ROLES}
    for oid in _ids("AGENT_PRINCIPAL_IDS"):
        role_map[oid] = {"name": f"{os.getenv('AGENT_NAME', 'triage')} agent", "kind": "agent", "roles": AGENT_ROLES}
    for oid in _ids("SERVICE_PRINCIPAL_IDS"):
        role_map[oid] = {"name": "service", "kind": "service", "roles": SERVICE_ROLES}
    if b64 := os.getenv("ROLE_MAP_B64"):  # explicit overrides; base64 avoids shell JSON-quoting problems
        role_map.update(json.loads(base64.b64decode(b64)))
    elif raw := os.getenv("ROLE_MAP"):
        role_map.update(json.loads(raw))
    return role_map


ROLE_MAP: dict[str, dict] = load_role_map()


@dataclass
class Principal:
    oid: str
    name: str
    kind: str
    roles: list[str] = field(default_factory=list)

    def has(self, role: str) -> bool:
        return role in self.roles


def principal_from_claims(claims: dict, role_map: dict[str, dict] | None = None) -> Principal:
    """Pure function (unit-tested): validated token claims -> Principal, or 401/403."""
    role_map = ROLE_MAP if role_map is None else role_map
    if not TENANT or claims.get("tid") != TENANT:
        raise HTTPException(401, "wrong tenant")
    oid = claims["oid"]
    entry = role_map.get(oid, {})
    token_roles = [r for r in claims.get("roles", []) if r in ALL_ROLES]
    roles = sorted(set(entry.get("roles", [])) | set(token_roles))
    if not roles:
        # Surface the oid so operators can onboard a new caller (e.g. a freshly deployed agent identity).
        raise HTTPException(403, {"error": "UNKNOWN_PRINCIPAL", "oid": oid, "appid": claims.get("appid") or claims.get("azp")})
    kind = entry.get("kind") or ("agent" if claims.get("idtyp") == "app" else "user")
    return Principal(oid, entry.get("name") or claims.get("name") or oid, kind, roles)


def authenticate(request: Request) -> Principal:
    if AUTH_DISABLED:
        p = Principal("local", "local-dev", request.headers.get("x-dev-kind", "user"), ALL_ROLES)
        request.state.principal = p
        return p
    if not TENANT:
        raise HTTPException(500, "AZURE_TENANT_ID is not configured")
    header = request.headers.get("authorization", "")
    if not header.lower().startswith("bearer "):
        raise HTTPException(401, "missing bearer token")
    token = header[7:]
    try:
        key = _jwks.get_signing_key_from_jwt(token).key
        claims = jwt.decode(token, key, algorithms=["RS256"], audience=AUDIENCES, issuer=ISSUERS,
                            options={"require": ["exp", "iat", "oid", "tid"]})
    except Exception as exc:
        raise HTTPException(401, f"invalid token: {type(exc).__name__}") from exc
    p = principal_from_claims(claims)
    request.state.principal = p  # read by the audit-trace middleware
    return p


def require(role: str):
    def dep(p: Principal = Depends(authenticate)) -> Principal:
        if not p.has(role):
            raise HTTPException(403, {"error": "MISSING_ROLE", "role": role, "principal": p.name})
        return p
    return dep
