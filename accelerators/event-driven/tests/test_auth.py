import pytest
from fastapi import HTTPException

import auth

TID = auth.TENANT


def test_unknown_principal_is_forbidden_and_oid_surfaced():
    with pytest.raises(HTTPException) as e:
        auth.principal_from_claims({"tid": TID, "oid": "x"}, {})
    assert e.value.status_code == 403 and e.value.detail["oid"] == "x"


def test_wrong_tenant_rejected():
    with pytest.raises(HTTPException) as e:
        auth.principal_from_claims({"tid": "other", "oid": "x"}, {"x": {"roles": auth.ALL_ROLES}})
    assert e.value.status_code == 401


def test_token_app_roles_are_honoured_and_filtered():
    read_role = auth.ROLE_NAMES["read"]
    p = auth.principal_from_claims({"tid": TID, "oid": "x", "roles": [read_role, "Bogus.Role"]}, {})
    assert p.roles == [read_role]


def test_role_map_from_principal_id_settings(monkeypatch):
    monkeypatch.setenv("ADMIN_PRINCIPAL_IDS", "admin1")
    monkeypatch.setenv("AGENT_PRINCIPAL_IDS", "agent1, agent2")
    m = auth.load_role_map()
    assert m["admin1"]["roles"] == auth.ALL_ROLES
    assert m["agent2"]["kind"] == "agent" and auth.ROLE_NAMES["approve"] not in m["agent2"]["roles"]
    assert auth.ROLE_NAMES["admin"] not in m["agent1"]["roles"]


def test_auth_bypass_refused_in_container_apps(monkeypatch):
    import importlib
    monkeypatch.setenv("CONTAINER_APP_NAME", "ca-api")
    with pytest.raises(RuntimeError):
        importlib.reload(auth)
    monkeypatch.delenv("CONTAINER_APP_NAME")
    importlib.reload(auth)
