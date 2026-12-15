import json
from pathlib import Path
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts" / "hooks"))

import egress_policy
import postdeploy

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
