"""Repo invariants that keep the scenario pack, IaC flavors, azd config and evals in sync.

These are the guard rails an AI coding agent (or a human) trips when a customization is half done.
"""

from __future__ import annotations

import json
import pathlib
import re
import runpy
import sys
import xml.etree.ElementTree as ET

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "scripts" / "hooks"))

import scenario  # noqa: E402
import knowledge_local  # noqa: E402
import run_evals  # noqa: E402


def test_offline_evals_pass():
    report = run_evals.offline(run_evals.load_dataset())
    assert report["failures"] == []
    assert run_evals.gate(report["metrics"], run_evals.thresholds()) == []


def test_agent_skills_are_mirrored_for_copilot_and_claude():
    gh = {p.relative_to(ROOT / ".github/skills"): p.read_bytes() for p in (ROOT / ".github/skills").rglob("SKILL.md")}
    cl = {p.relative_to(ROOT / ".claude/skills"): p.read_bytes() for p in (ROOT / ".claude/skills").rglob("SKILL.md")}
    assert gh and gh == cl, "edit .github/skills/<name>/SKILL.md and copy it to .claude/skills/<name>/"
    for text in gh.values():
        assert re.match(rb"---\r?\nname: [a-z0-9-]+\r?\ndescription: .+\r?\n---", text)


def test_azure_yaml_agent_name_matches_scenario_pack():
    text = (ROOT / "azure.yaml").read_text()
    assert re.search(rf"^\s+name: {re.escape(scenario.AGENT_NAME)}$", text, re.M)
    assert f"agentName: {scenario.AGENT_NAME}" in text
    assert f'"{scenario.AGENT_NAME}"' in (ROOT / "infra/terraform/variables.tf").read_text()
    assert f"'{scenario.AGENT_NAME}'" in (ROOT / "infra/bicep/main.bicep").read_text()


def test_bicep_and_terraform_expose_the_same_outputs():
    bicep = {name for layer in ("main.bicep", "egress/main.bicep")  # azure.yaml provisions both layers
             for name in re.findall(r"^output (\w+) ", (ROOT / "infra/bicep" / layer).read_text(), re.M)}
    tf = set(re.findall(r'^output "(\w+)"', (ROOT / "infra/terraform/outputs.tf").read_text(), re.M))
    assert bicep == tf, bicep ^ tf
    assert "EVENT_GRID_DLQ_CONTAINER_ID" in bicep
    assert "EVENT_GRID_DLQ_STORAGE_ACCOUNT_NAME" in bicep


def test_bicep_and_terraform_share_the_active_agent_run_cap():
    bicep_main = (ROOT / "infra/bicep/main.bicep").read_text()
    bicep_app = (ROOT / "infra/bicep/modules/app.bicep").read_text()
    terraform_variables = (ROOT / "infra/terraform/variables.tf").read_text()
    terraform_app = (ROOT / "infra/terraform/app.tf").read_text()
    assert re.search(r"param maxInflightAgentRuns int = 4", bicep_main)
    assert "maxInflightAgentRuns: maxInflightAgentRuns" in bicep_main
    assert "name: 'MAX_INFLIGHT_AGENT_RUNS', value: string(maxInflightAgentRuns)" in bicep_app
    assert re.search(r'variable "max_inflight_agent_runs" \{[^}]*default\s+=\s+4', terraform_variables, re.S)
    assert 'name  = "MAX_INFLIGHT_AGENT_RUNS"' in terraform_app
    assert "value = tostring(var.max_inflight_agent_runs)" in terraform_app


def test_bicep_and_terraform_wire_run_watchdog_settings():
    bicep_main = (ROOT / "infra/bicep/main.bicep").read_text()
    bicep_params = (ROOT / "infra/bicep/main.parameters.json").read_text()
    bicep_app = (ROOT / "infra/bicep/modules/app.bicep").read_text()
    terraform_variables = (ROOT / "infra/terraform/variables.tf").read_text()
    terraform_vars = (ROOT / "infra/terraform/main.tfvars.json").read_text()
    terraform_app = (ROOT / "infra/terraform/app.tf").read_text()
    assert "param agentRunTimeoutSeconds int = 300" in bicep_main
    assert "agentRunTimeoutSeconds: agentRunTimeoutSeconds" in bicep_main
    assert "param agentRunRetry string = '0'" in bicep_main
    assert "agentRunRetry: agentRunRetry" in bicep_main
    assert "name: 'AGENT_RUN_TIMEOUT_SECONDS', value: string(agentRunTimeoutSeconds)" in bicep_app
    assert "name: 'AGENT_RUN_RETRY', value: agentRunRetry" in bicep_app
    assert "${AGENT_RUN_TIMEOUT_SECONDS=300}" in bicep_params
    assert "${AGENT_RUN_RETRY=0}" in bicep_params
    assert re.search(r'variable "agent_run_timeout_seconds" \{[^}]*default\s+=\s+300', terraform_variables, re.S)
    assert re.search(r'variable "agent_run_retry" \{[^}]*default\s+=\s+"0"', terraform_variables, re.S)
    assert "${AGENT_RUN_TIMEOUT_SECONDS=300}" in terraform_vars
    assert "${AGENT_RUN_RETRY=0}" in terraform_vars
    assert 'name  = "AGENT_RUN_TIMEOUT_SECONDS"' in terraform_app
    assert "value = tostring(var.agent_run_timeout_seconds)" in terraform_app
    assert 'name  = "AGENT_RUN_RETRY"' in terraform_app
    assert "value = var.agent_run_retry" in terraform_app


def test_eventgrid_deadletter_destination_and_alert_exist_in_both_iac_flavors():
    bicep_storage = (ROOT / "infra/bicep/modules/storage.bicep").read_text()
    bicep_alerts = (ROOT / "infra/bicep/modules/alerts.bicep").read_text()
    tf_main = (ROOT / "infra/terraform/main.tf").read_text()
    tf_alerts = (ROOT / "infra/terraform/alerts.tf").read_text()
    assert "eventgrid-deadletters" in bicep_storage and "ba92f5b4-2d11-453d-a403-e96b0029c9fe" in bicep_storage
    assert "eventgrid-deadletters" in tf_main and "ba92f5b4-2d11-453d-a403-e96b0029c9fe" in tf_main
    assert re.search(r"resource eventGridDlqWriter [^{]+\{[^}]*scope:\s*dlqStorage", bicep_storage)
    assert re.search(r'resource "azurerm_role_assignment" "topic_to_eventgrid_dlq" \{[^}]*'
                     r"scope\s*=\s*azurerm_storage_account\.eventgrid_dlq\.id", tf_main)
    assert "DeadLetteredCount" in bicep_alerts and "DeadLetteredCount" in tf_alerts


def test_storage_sku_is_configurable_for_both_accounts_in_both_iac_flavors():
    bicep_params = json.loads((ROOT / "infra/bicep/main.parameters.json").read_text())["parameters"]
    tf_vars = json.loads((ROOT / "infra/terraform/main.tfvars.json").read_text())
    assert bicep_params["storageSku"]["value"] == tf_vars["storage_sku"] == "${STORAGE_SKU=Standard_LRS}"

    bicep_main = (ROOT / "infra/bicep/main.bicep").read_text()
    bicep_storage = (ROOT / "infra/bicep/modules/storage.bicep").read_text()
    tf_main = (ROOT / "infra/terraform/main.tf").read_text()
    assert "storageSku: storageSku" in bicep_main
    for name in ("storage", "dlqStorage"):
        assert re.search(rf"resource {name} 'Microsoft\.Storage/storageAccounts@[^']+' = \{{"
                         r"[^}]*sku: \{ name: storageSku \}", bicep_storage)
    for name in ("st", "eventgrid_dlq"):
        account = re.search(rf'^resource "azurerm_storage_account" "{name}" \{{(.*?)^\}}', tf_main, re.M | re.S)
        assert account and re.search(r'account_replication_type\s*=\s*trimprefix\(var\.storage_sku, "Standard_"\)',
                                     account[1])


def _iac_text(flavor: str) -> str:
    pattern = "**/*.bicep" if flavor == "bicep" else "*.tf"
    return "\n".join(p.read_text() for p in sorted((ROOT / "infra" / flavor).glob(pattern)))


def test_event_subscription_and_agent_roles_are_declared_in_both_iac_flavors():
    bicep, tf = _iac_text("bicep"), _iac_text("terraform")
    assert "Microsoft.EventGrid/topics/eventSubscriptions" in bicep
    assert 'resource "azurerm_eventgrid_event_subscription"' in tf
    for text in (bicep, tf):
        assert "deadLetterWithResourceIdentity" in text or "dead_letter_identity" in text
    # Agent roles use the same deterministic names the postdeploy hook bootstraps (scripts/hooks/_common.arm_guid).
    assert "guid(account.id, agentPrincipalId" in bicep
    assert "uuidv5(local.arm_guid_ns" in tf and 'method      = "PUT"' in tf


def test_iac_reads_no_keys_and_disables_local_auth():
    for flavor in ("bicep", "terraform"):
        text = _iac_text(flavor)
        for secret in ("listKeys(", "primary_shared_key", "instrumentation_key", "primary_access_key",
                       "authType: 'ApiKey'", "authType = \"ApiKey\""):
            assert secret not in text, f"{flavor} reads a key: {secret!r}"
    bicep, tf = _iac_text("bicep"), _iac_text("terraform")
    assert len(re.findall(r"disableLocalAuth: true", bicep, re.I)) >= 6  # AI, Search, SB, topic, App Insights, LAW
    assert len(re.findall(r"local_auth(entication)?_enabled\s+=\s+false", tf)) >= 5


def test_terraform_has_no_accidental_remote_backend_marker():
    # azd text-scans *.tf for `backend "` and then requires provider.conf.json, even inside a comment.
    has_marker = 'backend "' in _iac_text("terraform")
    assert has_marker == (ROOT / "infra/terraform/provider.conf.json").exists()


def test_bicep_and_terraform_accept_the_same_azd_settings():
    bicep = set(re.findall(r"\$\{(\w+)", (ROOT / "infra/bicep/main.parameters.json").read_text()))
    tf = set(re.findall(r"\$\{(\w+)", (ROOT / "infra/terraform/main.tfvars.json").read_text()))
    assert bicep == tf, bicep ^ tf


def test_every_azd_setting_is_documented():
    options = (ROOT / "docs/options.md").read_text()
    names = set(re.findall(r"\$\{(\w+)", (ROOT / "infra/bicep/main.parameters.json").read_text()))
    names -= {"AZURE_ENV_NAME", "AZURE_LOCATION", "AZURE_PRINCIPAL_ID", "AZURE_PRINCIPAL_TYPE", "SERVICE_API_IMAGE_NAME", "AGENT_PRINCIPAL_ID"}
    missing = [n for n in names if f"`{n}`" not in options]
    assert not missing, f"document these in docs/options.md: {missing}"


def test_select_iac_round_trip(tmp_path):
    import select_iac

    f = tmp_path / "azure.yaml"
    f.write_text((ROOT / "azure.yaml").read_text())
    terraform = select_iac.select("terraform", f)
    assert "provider: terraform\n      path: infra/terraform\n" in terraform and "infra/bicep" not in terraform
    bicep = select_iac.select("bicep", f)
    assert "provider: bicep\n      path: infra/bicep\n" in bicep and "path: infra/bicep/egress" in bicep
    assert bicep == (ROOT / "azure.yaml").read_text()


def test_postprovision_indexes_the_same_sections_the_agent_searches():
    import postprovision

    docs = postprovision.sections()
    assert len(docs) == len(knowledge_local._corpus())
    assert all(scenario.SECTION_ID.fullmatch(d["section_id"]) for d in docs)
    assert len({d["id"] for d in docs}) == len(docs)


def test_shared_workbook_is_valid_json():
    wb = json.loads((ROOT / "infra/shared/workbook.json").read_text())
    assert wb["items"]


def test_readme_hero_regeneration_preserves_each_cards_accent_border():
    diagrams = ROOT / "docs" / "diagrams"
    hero = runpy.run_path(str(diagrams / "hero.py"))
    ns = {"svg": "http://www.w3.org/2000/svg"}
    for theme, palette in hero["THEMES"].items():
        rendered = hero["render"](palette)
        svg = ET.fromstring(rendered)
        borders = svg.findall("svg:rect", ns)[:len(hero["STEPS"])]
        badges = svg.findall("svg:circle", ns)
        assert [card.get("stroke") for card in borders] == [badge.get("fill") for badge in badges]
        assert (diagrams / f"hero-{theme}.svg").read_text(encoding="utf-8") == rendered


def test_trend_flags_regressions_in_both_directions():
    import trend

    base = {"route_accuracy": 0.92, "forbidden_route_rate": 0.0}
    assert trend.regressions({"route_accuracy": 0.90, "forbidden_route_rate": 0.0}, base, 0.05) == []
    bad = trend.regressions({"route_accuracy": 0.80, "forbidden_route_rate": 0.1}, base, 0.05)
    assert [b.split(":")[0] for b in bad] == ["route_accuracy", "forbidden_route_rate"]
