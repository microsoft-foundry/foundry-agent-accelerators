from __future__ import annotations

import importlib.util
import json
import pathlib
import sys

import pytest

ROOT = pathlib.Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location(
    "run_eventgrid_dlq_drill", ROOT / "scripts" / "ops" / "run_eventgrid_dlq_drill.py"
)
drill = importlib.util.module_from_spec(SPEC)
sys.modules[SPEC.name] = drill
SPEC.loader.exec_module(drill)


def disposable_values():
    return {
        "AZURE_ENV_NAME": "dlq-test",
    }


def disposable_resource_group(**tags):
    return {
        "tags": {
            "azd-env-name": "dlq-test",
            "solution": "foundry-event-driven-agent-accelerator",
            "allow-dlq-drill": "true",
            **tags,
        }
    }


def test_disposable_environment_requires_exact_confirmation_and_all_tags():
    drill.validate_disposable_environment(
        "dlq-test", "dlq-test", disposable_values(), disposable_resource_group()
    )

    with pytest.raises(drill.DrillError, match="exactly match"):
        drill.validate_disposable_environment(
            "dlq-test", "other", disposable_values(), disposable_resource_group()
        )
    with pytest.raises(drill.DrillError, match="allow-dlq-drill"):
        drill.validate_disposable_environment(
            "dlq-test",
            "dlq-test",
            disposable_values(),
            disposable_resource_group(**{"allow-dlq-drill": "false"}),
        )


@pytest.mark.parametrize("environment", ["production", "claims-prod", "live"])
def test_disposable_environment_refuses_live_like_names(environment):
    with pytest.raises(drill.DrillError, match="refuses production"):
        drill.validate_disposable_environment(
            environment,
            environment,
            {"AZURE_ENV_NAME": environment},
            disposable_resource_group(**{"azd-env-name": environment}),
        )


def test_operator_ip_is_ipv4_and_limited_to_a_slash_28():
    # Azure Storage IP rules reject /31 and /32 CIDRs, so a single address must stay a bare address.
    assert drill.validate_operator_ip("20.62.0.17") == "20.62.0.17"
    assert drill.validate_operator_ip("20.62.0.17/32") == "20.62.0.17"
    assert drill.validate_operator_ip("20.62.0.16/28") == "20.62.0.16/28"
    with pytest.raises(drill.DrillError, match="/31"):
        drill.validate_operator_ip("20.62.0.16/31")
    with pytest.raises(drill.DrillError, match="public"):
        drill.validate_operator_ip("10.1.2.3")

    with pytest.raises(drill.DrillError, match="no broader than a /28"):
        drill.validate_operator_ip("20.62.0.0/27")
    with pytest.raises(drill.DrillError, match="IPv4"):
        drill.validate_operator_ip("2001:db8::1")


def test_operator_ip_overlap_is_not_treated_as_safe_coverage():
    existing = [{"ipAddressOrRange": "20.62.0.0/28"}]

    assert not drill.network_rule_covers(existing, "20.62.0.16/28")
    assert drill.network_rules_overlap(existing, "20.62.0.8/29")
    assert not drill.network_rules_overlap(existing, "20.62.0.16/28")


def test_queue_must_be_active_and_empty_in_every_message_state():
    empty_counts = {
        "activeMessageCount": 0,
        "deadLetterMessageCount": 0,
        "scheduledMessageCount": 0,
        "transferMessageCount": 0,
        "transferDeadLetterMessageCount": 0,
    }
    drill.require_queue_idle({"status": "Active", "countDetails": empty_counts})

    for field in empty_counts:
        counts = {**empty_counts, field: 1}
        with pytest.raises(drill.DrillError, match="not empty"):
            drill.require_queue_idle({"status": "Active", "countDetails": counts})

    with pytest.raises(drill.DrillError, match="all Service Bus queue message counts"):
        drill.require_queue_idle({"status": "Active", "countDetails": {"activeMessageCount": 0}})


def test_restore_messaging_activates_queue_before_restoring_retry_policy(monkeypatch):
    calls = []
    queue_status = "SendDisabled"
    attempts = 1

    def run_az(*args, **kwargs):
        nonlocal queue_status, attempts
        calls.append(args)
        if args[:3] == ("servicebus", "queue", "show"):
            return json.dumps({"status": queue_status})
        if args[:3] == ("servicebus", "queue", "update"):
            queue_status = "Active"
            return ""
        if args[:3] == ("eventgrid", "event-subscription", "update"):
            attempts = 8
            return ""
        raise AssertionError(f"Unexpected Azure CLI call: {args}")

    monkeypatch.setattr(drill, "run_az", run_az)
    monkeypatch.setattr(
        drill, "subscription_json", lambda _topic_id: {"retryPolicy": {"maxDeliveryAttempts": attempts}}
    )
    config = {
        "resource_group": "rg-test",
        "namespace": "sb-test",
        "queue": "queue-test",
        "topic_id": "/subscriptions/sub/resourceGroups/rg-test/providers/Microsoft.EventGrid/topics/topic",
    }
    state = {"queue_touched": True, "retry_touched": True, "original_attempts": 8}

    assert drill.restore_messaging(config, state) == []
    queue_restore = next(i for i, call in enumerate(calls) if call[:3] == ("servicebus", "queue", "update"))
    retry_restore = next(i for i, call in enumerate(calls) if call[:3] == ("eventgrid", "event-subscription", "update"))
    assert queue_restore < retry_restore
    assert queue_status == "Active"
    assert attempts == 8
    assert state == {"queue_touched": False, "retry_touched": False, "original_attempts": 8}


def test_restore_messaging_reports_failure_and_keeps_retry_flag(monkeypatch):
    monkeypatch.setattr(
        drill, "run_az", lambda *_args, **_kwargs: (_ for _ in ()).throw(drill.DrillError("queue unavailable"))
    )
    monkeypatch.setattr(
        drill, "subscription_json", lambda _topic_id: {"retryPolicy": {"maxDeliveryAttempts": 8}}
    )
    config = {
        "resource_group": "rg-test",
        "namespace": "sb-test",
        "queue": "queue-test",
        "topic_id": "/subscriptions/sub/resourceGroups/rg-test/providers/Microsoft.EventGrid/topics/topic",
    }
    state = {"queue_touched": True, "retry_touched": True, "original_attempts": 8}

    errors = drill.restore_messaging(config, state)

    assert errors and "queue restore" in errors[0]
    assert state["queue_touched"] is True
    assert state["retry_touched"] is False


def test_firewall_cleanup_removes_only_a_rule_added_by_this_drill(monkeypatch):
    calls = []
    current_rules = [{"ipAddressOrRange": "20.62.0.17"}]

    def run_az(*args, **kwargs):
        calls.append(args)
        if args[:3] == ("storage", "account", "show"):
            return json.dumps({"networkRuleSet": {"ipRules": current_rules}})
        if args[:4] == ("storage", "account", "network-rule", "remove"):
            current_rules.clear()
            return ""
        raise AssertionError(f"Unexpected Azure CLI call: {args}")

    monkeypatch.setattr(drill, "run_az", run_az)
    config = {"resource_group": "rg-test", "storage_account": "sttest"}
    state = {
        "operator_rule_add_attempted": True,
        "operator_ip": "20.62.0.17",
        "original_ip_rules": [],
    }

    assert drill.restore_operator_rule(config, state) == []
    assert sum(call[:4] == ("storage", "account", "network-rule", "remove") for call in calls) == 1
    assert current_rules == []
    assert state["operator_rule_add_attempted"] is False


def test_firewall_cleanup_preserves_a_preexisting_rule(monkeypatch):
    calls = []
    initial = [{"ipAddressOrRange": "20.62.0.0/24"}]
    monkeypatch.setattr(
        drill,
        "run_az",
        lambda *args, **kwargs: calls.append(args)
        or json.dumps({"networkRuleSet": {"ipRules": initial}}),
    )
    config = {"resource_group": "rg-test", "storage_account": "sttest"}
    state = {
        "operator_rule_add_attempted": True,
        "operator_ip": "20.62.0.17",
        "original_ip_rules": initial,
    }

    assert drill.restore_operator_rule(config, state) == []
    assert not any(call[:4] == ("storage", "account", "network-rule", "remove") for call in calls)
    assert state["operator_rule_add_attempted"] is False


def test_subscription_must_target_the_expected_queue_and_deadletter_container():
    subscription = {
        "provisioningState": "Succeeded",
        "deliveryWithResourceIdentity": {
            "destination": {
                "resourceId": "/subscriptions/sub/resourceGroups/rg/providers/Microsoft.ServiceBus/namespaces/ns/queues/q"
            }
        },
        "deadLetterWithResourceIdentity": {
            "deadLetterDestination": {
                "resourceId": "/subscriptions/sub/resourceGroups/rg/providers/Microsoft.Storage/storageAccounts/st",
                "blobContainerName": "eventgrid-deadletters",
            }
        },
    }

    drill.verify_subscription(
        subscription,
        subscription["deliveryWithResourceIdentity"]["destination"]["resourceId"],
        subscription["deadLetterWithResourceIdentity"]["deadLetterDestination"]["resourceId"],
    )
    subscription["deadLetterWithResourceIdentity"]["deadLetterDestination"]["blobContainerName"] = "other"

    with pytest.raises(drill.DrillError, match="different dead-letter container"):
        drill.verify_subscription(
            subscription,
            subscription["deliveryWithResourceIdentity"]["destination"]["resourceId"],
            subscription["deadLetterWithResourceIdentity"]["deadLetterDestination"]["resourceId"],
        )


# ---------------------------------------------------------------- full orchestration (Azure and the API faked)
SUB = "00000000-0000-0000-0000-000000000001"
RG = "rg-dlq-test"
PREFIX = f"/subscriptions/{SUB}/resourceGroups/{RG}/providers"
TOPIC = f"{PREFIX}/Microsoft.EventGrid/topics/evgt-test"
QUEUE = f"{PREFIX}/Microsoft.ServiceBus/namespaces/sb-test/queues/triage-events"
STORAGE = f"{PREFIX}/Microsoft.Storage/storageAccounts/stdlqtest"
CONTAINER = f"{STORAGE}/blobServices/default/containers/eventgrid-deadletters"
API = "https://api.dlq-test.example"


class FakeServer:
    API = API

    def __init__(self, sla_minutes=10, swept=False):
        self.client = type("Client", (), {"base_url": API})()
        self.sla_minutes = sla_minutes
        self.swept = swept
        self.status = "new"
        self.replayed = False
        self.submitted_at = drill.datetime.now(drill.timezone.utc).isoformat()

    def submit(self, key):
        assert key == "s1_glass_clean"
        return ["CLM-1"]

    def ok(self, value):
        return value

    def api(self, method, path):
        if path == "/admin/config":
            return {"sla_minutes": self.sla_minutes}
        assert (method, path) == ("GET", "/claims/CLM-1")
        events = [{"kind": "event_published",
                   "detail": {"type": "Contoso.Claims.Submitted", "event_id": "evt-1"}}]
        status = "human_triage" if self.swept else self.status
        if self.replayed:
            status = "auto_resolved"
            events += [{"kind": k} for k in ("dispatched", "agent_started", "auto_resolved")]
        return {"status": status, "events": events, "timings": {"submitted_at": self.submitted_at}}


class FakeReplay:
    def __init__(self, server):
        self.server = server
        self.published = []

    def download_blob(self, account, container, name):
        return json.dumps([{"id": "evt-1", "type": "Contoso.Claims.Submitted", "subject": "claims/CLM-1",
                            "data": {"claimId": "CLM-1"}, "deadletterreason": "MaxDeliveryAttemptsExceeded"}])

    def validate_events(self, payload):
        return [{k: v for k, v in payload[0].items() if k != "deadletterreason"}]

    def topic_endpoint(self, topic_id):
        return "https://evgt-test.eastus2-1.eventgrid.azure.net/api/events"

    def publish_events(self, endpoint, token, events):
        self.published.append(events)
        self.server.replayed = True
        return 200


def orchestrate(monkeypatch, tmp_path, server, **arg_overrides):
    state = {"queue": "Active", "attempts": 30, "blobs": []}
    calls = []

    def run_az(*args, **kwargs):
        calls.append(args)
        if args[:2] == ("account", "show"):
            return json.dumps({"id": SUB})
        if args[:2] == ("group", "show"):
            return json.dumps(disposable_resource_group())
        if args[:3] == ("eventgrid", "topic", "show"):
            return json.dumps({"identity": {"principalId": "topic-mi"}})
        if args[:3] == ("servicebus", "queue", "show"):
            counts = dict.fromkeys(("activeMessageCount", "deadLetterMessageCount", "scheduledMessageCount",
                                    "transferMessageCount", "transferDeadLetterMessageCount"), 0)
            return json.dumps({"status": state["queue"], "countDetails": counts})
        if args[:3] == ("servicebus", "queue", "update"):
            state["queue"] = args[args.index("--status") + 1]
            return ""
        if args[:3] == ("eventgrid", "event-subscription", "update"):
            state["attempts"] = int(args[args.index("--set") + 1].rsplit("=", 1)[1])
            return ""
        if args[:3] == ("storage", "account", "show"):
            return json.dumps({"publicNetworkAccess": "Enabled", "allowSharedKeyAccess": False,
                               "allowBlobPublicAccess": False,
                               "networkRuleSet": {"defaultAction": "Deny", "bypass": "AzureServices", "ipRules": []}})
        if args[:2] == ("account", "get-access-token"):
            return "token"
        raise AssertionError(f"Unexpected Azure CLI call: {args}")

    def subscription_json(_topic_id, name="to-triage-events"):
        return {"provisioningState": "Succeeded", "retryPolicy": {"maxDeliveryAttempts": state["attempts"]},
                "deliveryWithResourceIdentity": {"destination": {"resourceId": QUEUE}},
                "deadLetterWithResourceIdentity": {"deadLetterDestination": {
                    "resourceId": STORAGE, "blobContainerName": "eventgrid-deadletters"}}}

    def list_blob_names(_account):
        # The event dead-letters once the queue refuses sends.
        if state["queue"] == "SendDisabled" and not state["blobs"]:
            state["blobs"].append("dlq/evt-1.json")
        return list(state["blobs"])

    values = {"AZURE_ENV_NAME": "dlq-test", "AZURE_SUBSCRIPTION_ID": SUB, "AZURE_RESOURCE_GROUP": RG,
              "EVENT_GRID_TOPIC_ID": TOPIC, "SERVICE_BUS_QUEUE_ID": QUEUE, "EVENT_GRID_DLQ_CONTAINER_ID": CONTAINER,
              "EVENT_GRID_DLQ_STORAGE_ACCOUNT_NAME": "stdlqtest", "API_URL": API}
    replay = FakeReplay(server)
    monkeypatch.setattr(drill, "run_az", run_az)
    monkeypatch.setattr(drill, "subscription_json", subscription_json)
    monkeypatch.setattr(drill, "list_blob_names", list_blob_names)
    monkeypatch.setattr(drill, "load_azd_environment", lambda _env: dict(values))
    monkeypatch.setattr(drill, "load_replay_module", lambda: replay)
    monkeypatch.setattr(drill, "load_console_server", lambda _values: server)
    monkeypatch.setattr(drill, "make_report_path", lambda _env: tmp_path / "report.json")
    monkeypatch.setattr(drill.time, "sleep", lambda _seconds: None)
    argv = ["--environment", "dlq-test", "--confirm-disposable-environment", "dlq-test", "--confirm",
            "--confirm-replay", *arg_overrides.pop("extra", [])]
    return drill.parse_args(argv), state, replay, calls


def test_full_drill_replays_once_restores_settings_and_writes_report(monkeypatch, tmp_path):
    server = FakeServer()
    args, state, replay, _calls = orchestrate(monkeypatch, tmp_path, server)

    report = drill.run_drill(args)

    assert report["status"] == "passed"
    assert report["claim_status"] == "auto_resolved" and report["source_blob_retained"]
    assert len(replay.published) == 1 and replay.published[0][0]["id"] == "evt-1"
    assert state["queue"] == "Active" and state["attempts"] == 30
    assert json.loads((tmp_path / "report.json").read_text())["status"] == "passed"


def test_report_write_failure_fails_the_drill(monkeypatch, tmp_path):
    args, state, _replay, _calls = orchestrate(monkeypatch, tmp_path, FakeServer())
    monkeypatch.setattr(drill, "save_report", lambda *_a: (_ for _ in ()).throw(OSError("disk full")))

    with pytest.raises(drill.DrillError, match="Could not save the drill report"):
        drill.run_drill(args)
    assert state["queue"] == "Active" and state["attempts"] == 30


def test_main_exits_nonzero_when_report_cannot_be_saved(monkeypatch, tmp_path):
    orchestrate(monkeypatch, tmp_path, FakeServer())
    monkeypatch.setattr(drill, "save_report", lambda *_a: (_ for _ in ()).throw(OSError("disk full")))

    assert drill.main(["--environment", "dlq-test", "--confirm-disposable-environment", "dlq-test",
                       "--confirm", "--confirm-replay"]) == 1


def test_claim_swept_to_human_triage_is_not_replayed(monkeypatch, tmp_path):
    server = FakeServer(swept=True)
    args, state, replay, _calls = orchestrate(monkeypatch, tmp_path, server)

    with pytest.raises(drill.DrillError, match="not `new`"):
        drill.run_drill(args)
    assert replay.published == []
    assert state["queue"] == "Active" and state["attempts"] == 30


def test_sla_too_short_refuses_before_waiting(monkeypatch, tmp_path):
    args, state, replay, _calls = orchestrate(monkeypatch, tmp_path, FakeServer(sla_minutes=1))

    with pytest.raises(drill.DrillError, match="raise sla_minutes"):
        drill.run_drill(args)
    assert replay.published == []
    assert state["queue"] == "Active" and state["attempts"] == 30


def test_console_bound_to_another_api_is_refused(monkeypatch):
    other = FakeServer()
    other.API = "https://other.example"
    other.client.base_url = "https://other.example"
    monkeypatch.setitem(sys.modules, "server", other)
    monkeypatch.setenv("TRIAGE_API_URL", "https://other.example")
    monkeypatch.setenv("API_URL", "unset")
    monkeypatch.setenv("AZURE_ENV_NAME", "unset")

    with pytest.raises(drill.DrillError, match="refusing to write"):
        drill.load_console_server({"AZURE_ENV_NAME": "dlq-test", "API_URL": API})


def test_console_loader_pins_triage_api_url_to_selected_environment(monkeypatch):
    monkeypatch.setitem(sys.modules, "server", FakeServer())
    monkeypatch.setenv("TRIAGE_API_URL", "https://other.example")
    monkeypatch.setenv("API_URL", "unset")
    monkeypatch.setenv("AZURE_ENV_NAME", "unset")

    drill.load_console_server({"AZURE_ENV_NAME": "dlq-test", "API_URL": API})

    assert drill.os.environ["TRIAGE_API_URL"] == API
