from __future__ import annotations

import json
import pathlib
import sys
import uuid

import pytest

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts" / "hooks"))

import _common  # noqa: E402
import postprovision  # noqa: E402

TOPIC = "/subscriptions/sub/resourceGroups/rg/providers/Microsoft.EventGrid/topics/topic"
HEALTHY = {
    "name": "to-triage-events",
    "provisioningState": "Succeeded",
    "deadLetterWithResourceIdentity": {
        "deadLetterDestination": {"endpointType": "StorageBlob", "blobContainerName": "eventgrid-deadletters"},
    },
}


def _show(monkeypatch, payload):
    monkeypatch.setattr(postprovision, "run", lambda *args, check=True: json.dumps(payload) if payload else "")


def test_verify_accepts_iac_subscription_with_deadletter(monkeypatch):
    _show(monkeypatch, HEALTHY)
    postprovision.verify_event_subscription({"EVENT_GRID_TOPIC_ID": TOPIC})


@pytest.mark.parametrize("payload", [
    None,
    {**HEALTHY, "deadLetterWithResourceIdentity": None},
    {**HEALTHY, "provisioningState": "Failed"},
])
def test_verify_fails_deploy_when_event_path_is_broken(monkeypatch, payload):
    _show(monkeypatch, payload)
    with pytest.raises(SystemExit, match="azd provision"):
        postprovision.verify_event_subscription({"EVENT_GRID_TOPIC_ID": TOPIC})


def test_arm_guid_matches_bicep_guid():
    # Vectors from a live ARM deployment: guid('hello') and guid('a', 'b', 'c').
    assert _common.arm_guid("hello") == "520f8434-fe3a-5d99-888d-450a827486a1"
    assert _common.arm_guid("a", "b", "c") == str(uuid.uuid5(_common.ARM_GUID_NAMESPACE, "a-b-c"))


SCOPE = "/subscriptions/s/resourceGroups/rg/providers/Microsoft.CognitiveServices/accounts/ai"


def _role_calls(monkeypatch, existing):
    calls = []

    def fake_run(*args, check=True):
        calls.append(args)
        return json.dumps(existing) if args[1:4] == ("role", "assignment", "list") else ""

    monkeypatch.setattr(_common, "run", fake_run)
    return calls


def test_ensure_role_creates_with_iac_name(monkeypatch):
    calls = _role_calls(monkeypatch, [])
    _common.ensure_role("pid", "role", SCOPE)
    create = next(c for c in calls if c[1:4] == ("role", "assignment", "create"))
    assert create[create.index("--name") + 1] == _common.arm_guid(SCOPE, "pid", "role")


def test_ensure_role_is_noop_when_iac_name_exists(monkeypatch):
    name = _common.arm_guid(SCOPE, "pid", "role")
    calls = _role_calls(monkeypatch, [{"id": f"{SCOPE}/x/{name}", "name": name, "scope": SCOPE}])
    _common.ensure_role("pid", "role", SCOPE)
    assert [c[1:4] for c in calls] == [("role", "assignment", "list")]


def test_ensure_role_replaces_randomly_named_assignment_but_ignores_inherited(monkeypatch):
    calls = _role_calls(monkeypatch, [
        {"id": "/subscriptions/s/x/inherited", "name": "inherited", "scope": "/subscriptions/s"},
        {"id": f"{SCOPE}/x/random", "name": "random", "scope": SCOPE.lower()},
    ])
    _common.ensure_role("pid", "role", SCOPE)
    ops = [c[1:4] for c in calls]
    assert ops == [("role", "assignment", "list"), ("role", "assignment", "delete"), ("role", "assignment", "create")]
    assert calls[1][calls[1].index("--ids") + 1] == f"{SCOPE}/x/random"