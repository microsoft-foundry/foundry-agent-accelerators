import json
from pathlib import Path
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts" / "hooks"))

import egress_policy
import postdeploy
import predown
import preprovision

POLICY_ID = ("/subscriptions/00000000-0000-0000-0000-000000000001/resourceGroups/shared"
             "/providers/Microsoft.CognitiveServices/accounts/ai-test/raiPolicies/egress-test")


@pytest.fixture
def policy_file(tmp_path, monkeypatch):
    target = tmp_path / ".azure" / "egress-policy.json"
    monkeypatch.setattr(egress_policy, "TARGET", target)
    return target


def test_early_hooks_can_seed_a_placeholder_but_deploy_requires_a_real_policy(policy_file):
    egress_policy.write({}, allow_missing=True)
    assert json.loads(policy_file.read_text())["raiPolicyName"] == egress_policy.PLACEHOLDER

    for policy_id in ("", egress_policy.PLACEHOLDER, "bad-policy-id"):
        with pytest.raises(SystemExit, match="run `azd provision` first"):
            egress_policy.write({"EGRESS_POLICY_ID": policy_id})

    egress_policy.write({"EGRESS_POLICY_ID": POLICY_ID})
    assert json.loads(policy_file.read_text()) == {"type": "rai_policy", "raiPolicyName": POLICY_ID}


def test_postdeploy_fails_when_readiness_never_succeeds(monkeypatch):
    monkeypatch.setattr(postdeploy, "wait_until_ready", lambda *_args, **_kwargs: False)

    with pytest.raises(SystemExit, match="hosted agent readiness failed"):
        postdeploy.require_agent_ready("https://foundry.example", "claims-triage")


def test_postdeploy_continues_when_readiness_succeeds(monkeypatch):
    monkeypatch.setattr(postdeploy, "wait_until_ready", lambda *_args, **_kwargs: True)

    assert postdeploy.require_agent_ready("https://foundry.example", "claims-triage") is None


def test_scenario_switch_syncs_agent_name_and_principal_on_the_api():
    current = {"AGENT_PRINCIPAL_IDS": "old-pid", "AGENT_NAME": "incident-triage", "OTHER": "x"}
    assert postdeploy.api_env_updates(current, "new-pid", "rfp-response") == [
        "AGENT_PRINCIPAL_IDS=new-pid", "AGENT_NAME=rfp-response"]
    # Same pack, principal already authorized: only the stale label is fixed.
    assert postdeploy.api_env_updates({**current, "AGENT_PRINCIPAL_IDS": "new-pid"}, "new-pid", "rfp-response") == [
        "AGENT_NAME=rfp-response"]
    assert postdeploy.api_env_updates({"AGENT_PRINCIPAL_IDS": "p", "AGENT_NAME": "n"}, "p", "n") == []


@pytest.mark.parametrize("revision", [None, "", "ca-demo-api--ready", RuntimeError("az login required")])
def test_preprovision_clears_stale_values_only_without_a_ready_api(monkeypatch, policy_file, revision):
    values = {
        "AZURE_ENV_NAME": "demo", "AZURE_SUBSCRIPTION_ID": "sub",
        "SERVICE_API_IMAGE_NAME": "crdemo.azurecr.io/api:old", "AGENT_PRINCIPAL_ID": "old-pid",
    }
    prefix = "/subscriptions/sub/resourceGroups/"
    tags = {"azd-env-name": "demo", "azd-service-name": "api"}
    ours = prefix + "rg-demo/providers/Microsoft.App/containerApps/ca-demo-api"
    apps = [{"id": prefix + "unrelated/providers/Microsoft.App/containerApps/ca-demo-api", "tags": tags},
            {"id": ours + "-untagged", "tags": None}]
    if revision is not None:
        apps.append({"id": ours, "tags": tags})

    def fake_run(*args):
        if args[2] == "list":
            assert args[args.index("--subscription") + 1] == "sub"
            return json.dumps(apps)
        assert args[args.index("--ids") + 1] == ours
        if isinstance(revision, RuntimeError):
            raise revision
        return revision

    updates = []
    monkeypatch.setattr(preprovision, "env", lambda: values)
    monkeypatch.setattr(preprovision, "run", fake_run)
    monkeypatch.setattr(preprovision, "azd_set", lambda key, value: updates.append((key, value)))
    preprovision.main()
    assert updates == (
        [("SERVICE_API_IMAGE_NAME", ""), ("AGENT_PRINCIPAL_ID", "")] if revision in (None, "") else []
    )
    assert json.loads(policy_file.read_text())["raiPolicyName"] == egress_policy.PLACEHOLDER


@pytest.mark.parametrize(("opt_in", "shared", "project_tag", "should_clean"), [
    ("demo", False, "demo", True),
    ("", False, "demo", False),
    ("other", False, "demo", False),
    ("demo", True, "demo", False),
    ("demo", False, "other", False),
])
def test_predown_requires_confirmation_and_ownership(monkeypatch, opt_in, shared, project_tag, should_clean):
    project = "https://ai-demo-abc123.services.ai.azure.com/api/projects/proj-demo"
    values = {
        "AZURE_ENV_NAME": "demo", "AZURE_SUBSCRIPTION_ID": "sub",
        "AZURE_RESOURCE_GROUP": "rg-demo", "AZURE_AI_PROJECT_ENDPOINT": project,
        "AZD_CONFIRM_FOUNDRY_CLEANUP": opt_in,
    }
    if shared:
        values["EXISTING_RESOURCE_GROUP"] = "rg-demo"
    monkeypatch.setattr(predown, "env", lambda: values)
    monkeypatch.setattr(predown.sys.stdin, "isatty", lambda: False)
    monkeypatch.setattr(predown, "run", lambda _, resource, *_args: json.dumps(
        {"azd-env-name": "demo" if resource == "group" else project_tag}))
    tokens = []
    monkeypatch.setattr(predown, "token", lambda resource: tokens.append(resource) or "tok")
    cleaned = []
    monkeypatch.setattr(predown, "cleanup", lambda endpoint, *_: cleaned.append(endpoint))
    predown.main()
    assert tokens == (["https://ai.azure.com"] if should_clean else [])
    assert cleaned == ([project] if should_clean else [])


def test_predown_cleans_paginated_objects_and_tolerates_missing_objects(monkeypatch):
    project = "https://foundry.example/api/projects/demo"
    listings = {
        "routines?api-version=v1": {"value": []},  # The configured routine is still deleted.
        "agents?api-version=v1": {"data": [{"name": "claims-triage"}], "has_more": True, "last_id": "cursor"},
        "agents?api-version=v1&after=cursor": {"data": [{"name": "incident-triage"}]},
        "toolboxes?api-version=v1": {"data": [{"name": "tb-claims-triage-reminder"}]},
    }
    deleted = []

    def fake_http(method, url, _tok):
        path = url.removeprefix(f"{project}/")
        if method == "GET":
            return 200, listings[path]
        assert method == "DELETE"
        deleted.append(path)
        return (404 if "incident" in path else 200), {}

    monkeypatch.setattr(predown, "http", fake_http)
    predown.cleanup(project, "tok", {"AGENT_NAME": "claims-triage"})
    assert deleted == [
        "routines/rt-triage?api-version=v1",
        "agents/claims-triage?api-version=v1&force=true",
        "agents/incident-triage?api-version=v1&force=true",
        "toolboxes/tb-claims-triage-reminder?api-version=v1",
        "toolboxes/tb-claims-triage-knowledge?api-version=v1",
    ]


def test_predown_deletes_known_toolboxes_when_listing_fails(monkeypatch):
    project = "https://foundry.example/api/projects/demo"
    deleted = []

    def fake_http(method, url, _tok):
        if method == "GET":
            return 404, {}
        deleted.append(url.removeprefix(f"{project}/"))
        return 204, {}

    monkeypatch.setattr(predown, "http", fake_http)
    predown.cleanup(project, "tok", {"AGENT_NAME": "claims-triage", "KNOWLEDGE_TOOLBOX_NAME": "tb-custom-kb"})
    assert [path for path in deleted if path.startswith("toolboxes/")] == [
        "toolboxes/tb-claims-triage-reminder?api-version=v1",
        "toolboxes/tb-custom-kb?api-version=v1",
    ]
