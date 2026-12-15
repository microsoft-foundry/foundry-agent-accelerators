"""Run a guarded Event Grid DLQ failure-and-replay drill against one disposable azd environment."""

from __future__ import annotations

import argparse
import importlib.util
import ipaddress
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SUBSCRIPTION_RE = re.compile(r"^/subscriptions/([^/]+)/resourceGroups/([^/]+)/providers/", re.I)
FORBIDDEN_ENV_WORDS = {"live", "prod", "production", "stage", "staging"}
# The legacy value keeps environments provisioned before the rename drillable.
SOLUTION_TAGS = {"foundry-event-driven-agent-accelerator", "foundry-triage-agent-accelerator"}
DLQ_DRILL_TAG = "allow-dlq-drill"


class DrillError(RuntimeError):
    pass


def run_command(tool: str, *args: str, timeout: int = 120) -> str:
    exe = shutil.which(tool)
    if not exe:
        raise DrillError(f"Required CLI `{tool}` was not found on PATH")
    try:
        result = subprocess.run([exe, *args], cwd=ROOT, capture_output=True, text=True, timeout=timeout)
    except (OSError, subprocess.SubprocessError) as exc:
        raise DrillError(f"`{tool} {' '.join(args[:3])}` could not run: {exc}") from exc
    if result.returncode:
        message = result.stderr.strip() or result.stdout.strip()
        raise DrillError(f"`{tool} {' '.join(args[:3])}` failed: {message[:800]}")
    return result.stdout.strip()


def run_az(*args: str, timeout: int = 120) -> str:
    return run_command("az", *args, timeout=timeout)


def parse_azd_values(text: str) -> dict[str, str]:
    values = {}
    for line in text.splitlines():
        if "=" not in line or line.lstrip().startswith("#"):
            continue
        key, value = line.split("=", 1)
        value = value.strip()
        if value:
            try:
                parts = shlex.split(value)
                value = parts[0] if parts else ""
            except ValueError as exc:
                raise DrillError(f"Could not parse azd environment value `{key.strip()}`") from exc
        values[key.strip()] = value
    return values


def load_azd_environment(environment: str) -> dict[str, str]:
    output = run_command("azd", "env", "get-values", "--environment", environment)
    values = parse_azd_values(output)
    required = (
        "AZURE_SUBSCRIPTION_ID",
        "AZURE_RESOURCE_GROUP",
        "EVENT_GRID_TOPIC_ID",
        "SERVICE_BUS_QUEUE_ID",
        "EVENT_GRID_DLQ_CONTAINER_ID",
        "EVENT_GRID_DLQ_STORAGE_ACCOUNT_NAME",
        "API_URL",
    )
    missing = [key for key in required if not values.get(key)]
    if missing:
        raise DrillError(f"azd environment `{environment}` is missing: {', '.join(missing)}")
    values.setdefault("AZURE_ENV_NAME", environment)
    return values


def resource_scope(resource_id: str) -> tuple[str, str]:
    match = SUBSCRIPTION_RE.match(resource_id)
    if not match:
        raise DrillError(f"Expected a subscription-scoped Azure resource ID, received `{resource_id}`")
    return match.group(1).lower(), match.group(2).lower()


def validate_disposable_environment(environment: str, confirmation: str, values: dict[str, str],
                                   resource_group: dict) -> None:
    if confirmation != environment:
        raise DrillError("--confirm-disposable-environment must exactly match --environment")
    words = set(re.split(r"[^a-z0-9]+", environment.lower()))
    if words & FORBIDDEN_ENV_WORDS:
        raise DrillError("The DLQ drill refuses production, staging, and live environment names")
    if values.get("AZURE_ENV_NAME", environment) != environment:
        raise DrillError("The azd environment name does not match the requested environment")
    tags = {str(key).lower(): str(value).lower() for key, value in (resource_group.get("tags") or {}).items()}
    if tags.get("azd-env-name") != environment.lower():
        raise DrillError("Resource group azd-env-name tag does not match the selected environment")
    if tags.get("solution") not in SOLUTION_TAGS:
        raise DrillError("Resource group is not tagged as a Foundry Event-Driven Agent Accelerator deployment")
    if tags.get(DLQ_DRILL_TAG) != "true":
        raise DrillError(
            f"Mark only a disposable test resource group with `{DLQ_DRILL_TAG}=true` before running this drill"
        )


def validate_operator_ip(value: str) -> str:
    """Return the form Azure Storage IP rules accept: a bare address, or a /28-/30 CIDR (not /31 or /32)."""
    try:
        network = ipaddress.ip_network(value, strict=False)
    except ValueError as exc:
        raise DrillError("--operator-ip must be an IPv4 address or narrow IPv4 CIDR") from exc
    if network.version != 4 or network.prefixlen < 28:
        raise DrillError("--operator-ip must be IPv4 and no broader than a /28")
    if not network.is_global:
        raise DrillError("--operator-ip must be a public IPv4 address; Storage IP rules ignore private ranges")
    if network.prefixlen == 31:
        raise DrillError("Azure Storage IP rules do not support /31; pass a single address or a /28-/30 range")
    if network.prefixlen == 32:
        return str(network.network_address)
    return str(network)


def network_rule_covers(rules: list[dict], requested: str) -> bool:
    network = ipaddress.ip_network(requested, strict=False)
    for rule in rules:
        try:
            existing = ipaddress.ip_network(rule.get("ipAddressOrRange", ""), strict=False)
        except ValueError:
            continue
        if network.subnet_of(existing):
            return True
    return False


def network_rules_overlap(rules: list[dict], requested: str) -> bool:
    network = ipaddress.ip_network(requested, strict=False)
    for rule in rules:
        try:
            existing = ipaddress.ip_network(rule.get("ipAddressOrRange", ""), strict=False)
        except ValueError:
            continue
        if network.overlaps(existing):
            return True
    return False


def load_replay_module():
    path = ROOT / "scripts" / "ops" / "replay_eventgrid_dlq.py"
    spec = importlib.util.spec_from_file_location("replay_eventgrid_dlq", path)
    if not spec or not spec.loader:
        raise DrillError(f"Could not load replay helper at {path}")
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def require_bound_api(server, api_url: str) -> None:
    """Refuse to write unless the console client targets exactly the selected environment's API."""
    expected = api_url.rstrip("/")
    actual = str(getattr(server, "API", "")).rstrip("/")
    client = getattr(server, "client", None)
    base = str(getattr(client, "base_url", "")).rstrip("/")
    if actual != expected or base != expected:
        raise DrillError(
            f"The console client targets `{actual or base or 'nothing'}`, not the selected API `{expected}`; "
            "refusing to write. Unset TRIAGE_API_URL and run the drill in a fresh process."
        )


def load_console_server(values: dict[str, str]):
    for key, value in values.items():
        os.environ[key] = value
    os.environ["AZURE_ENV_NAME"] = values["AZURE_ENV_NAME"]
    # The console prefers TRIAGE_API_URL over API_URL; pin both so an inherited override cannot redirect writes.
    os.environ["TRIAGE_API_URL"] = values["API_URL"]
    console = str(ROOT / "src" / "console")
    if console not in sys.path:
        sys.path.insert(0, console)
    server = sys.modules.get("server")
    if server is None:
        try:
            import server
        except ImportError as exc:
            raise DrillError("Install src/console/requirements.txt before running the live DLQ drill") from exc
    require_bound_api(server, values["API_URL"])
    return server


def replay_deadline(server, claim: dict, margin_seconds: int = 90) -> float:
    """Epoch seconds after which the API's SLA sweeper may route the claim to human triage instead of the agent."""
    try:
        sla_minutes = float(server.ok(server.api("GET", "/admin/config")).get("sla_minutes", 10))
    except Exception:
        sla_minutes = 10.0
    submitted = datetime.fromisoformat((claim.get("timings") or {})["submitted_at"])
    return submitted.timestamp() + sla_minutes * 60 - margin_seconds


def require_replayable(server, claim_id: str, deadline: float, now=time.time) -> None:
    claim = server.ok(server.api("GET", f"/claims/{claim_id}"))
    if claim.get("status") != "new":
        raise DrillError(
            f"Claim {claim_id} is `{claim.get('status')}`, not `new`; a replay would not reach the agent "
            "(the SLA sweeper routes overdue claims to human triage). Raise sla_minutes in this disposable "
            "environment or confirm replay sooner."
        )
    if now() > deadline:
        raise DrillError(
            f"Claim {claim_id} is too close to its SLA for a meaningful replay; raise sla_minutes in this "
            "disposable environment or confirm replay sooner."
        )


def account_from_container_id(container_id: str) -> str:
    marker = "/blobServices/default/containers/"
    if marker.lower() not in container_id.lower():
        raise DrillError("EVENT_GRID_DLQ_CONTAINER_ID is not a Blob container resource ID")
    return container_id[:container_id.lower().index(marker.lower())]


def list_blob_names(storage_account: str) -> list[str]:
    raw = run_az(
        "storage", "blob", "list",
        "--account-name", storage_account,
        "--container-name", "eventgrid-deadletters",
        "--auth-mode", "login",
        "--only-show-errors",
        "--query", "[].name",
        "-o", "json",
    )
    try:
        names = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise DrillError("Azure CLI returned invalid JSON while listing the DLQ container") from exc
    if not isinstance(names, list) or not all(isinstance(name, str) for name in names):
        raise DrillError("Azure CLI returned an unexpected DLQ blob listing")
    return names


def get_blob_payload(replay, storage_account: str, blob_name: str):
    raw = replay.download_blob(storage_account, "eventgrid-deadletters", blob_name)
    try:
        payload = json.loads(raw)
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise DrillError(f"DLQ blob `{blob_name}` does not contain valid JSON") from exc
    events = payload if isinstance(payload, list) else [payload]
    return payload, events


def find_drill_blob(replay, storage_account: str, existing_blobs: set[str], event_id: str,
                    claim_id: str, timeout_seconds: int, sleeper=time.sleep) -> tuple[str, dict, list[dict]]:
    deadline = time.monotonic() + timeout_seconds
    inspected: set[str] = set()
    while time.monotonic() < deadline:
        for blob_name in set(list_blob_names(storage_account)) - existing_blobs - inspected:
            inspected.add(blob_name)
            payload, events = get_blob_payload(replay, storage_account, blob_name)
            matching = [
                event for event in events
                if isinstance(event, dict)
                and event.get("id") == event_id
                and isinstance(event.get("data"), dict)
                and event["data"].get("claimId") == claim_id
            ]
            if not matching:
                continue
            if len(events) != 1 or len(matching) != 1:
                raise DrillError("The DLQ blob was not a single-event batch; refusing an ambiguous replay")
            try:
                clean_events = replay.validate_events(payload)
            except ValueError as exc:
                raise DrillError(f"Refusing to replay the captured DLQ event: {exc}") from exc
            return blob_name, events[0], clean_events
        sleeper(min(15, max(1, deadline - time.monotonic())))
    raise DrillError(f"No DLQ blob appeared for claim {claim_id} within {timeout_seconds} seconds")


def subscription_json(topic_id: str, name: str = "to-triage-events") -> dict:
    raw = run_az(
        "eventgrid", "event-subscription", "show",
        "--source-resource-id", topic_id,
        "--name", name,
        "--only-show-errors",
        "-o", "json",
    )
    try:
        return json.loads(raw)
    except json.JSONDecodeError as exc:
        raise DrillError("Azure CLI returned invalid Event Grid subscription JSON") from exc


def verify_subscription(subscription: dict, queue_id: str, storage_id: str) -> None:
    if subscription.get("provisioningState") != "Succeeded":
        raise DrillError("Event Grid subscription is not in Succeeded state")
    queue = ((subscription.get("deliveryWithResourceIdentity") or {}).get("destination") or {}).get("resourceId")
    deadletter = (
        (subscription.get("deadLetterWithResourceIdentity") or {}).get("deadLetterDestination") or {}
    )
    if queue and queue.lower() != queue_id.lower():
        raise DrillError("Event Grid subscription points to a different Service Bus queue")
    if not queue:
        raise DrillError("Event Grid subscription has no managed-identity queue destination")
    if deadletter.get("resourceId", "").lower() != storage_id.lower():
        raise DrillError("Event Grid subscription points to a different dead-letter storage account")
    if deadletter.get("blobContainerName", "").lower() != "eventgrid-deadletters":
        raise DrillError("Event Grid subscription points to a different dead-letter container")


def require_queue_idle(queue: dict) -> None:
    if queue.get("status") != "Active":
        raise DrillError(f"Service Bus queue status is {queue.get('status')!r}; expected Active")
    details = queue.get("countDetails")
    count_fields = (
        "activeMessageCount",
        "deadLetterMessageCount",
        "scheduledMessageCount",
        "transferMessageCount",
        "transferDeadLetterMessageCount",
    )
    if not isinstance(details, dict) or any(details.get(field) is None for field in count_fields):
        raise DrillError("Could not verify all Service Bus queue message counts; refusing to interrupt it")
    if any(int(details[field]) != 0 for field in count_fields):
        raise DrillError("Service Bus queue is not empty; refusing to disable sends during active work")


def event_id_for_claim(server, claim_id: str) -> str:
    claim = server.ok(server.api("GET", f"/claims/{claim_id}"))
    for item in claim.get("events", []):
        detail = item.get("detail") or {}
        if item.get("kind") == "event_published" and detail.get("type") == "Contoso.Claims.Submitted":
            event_id = detail.get("event_id")
            if isinstance(event_id, str) and event_id.strip():
                return event_id
    raise DrillError("The claims API did not record the submitted CloudEvent ID")


def wait_for_claim(server, claim_id: str, timeout_seconds: int, sleeper=time.sleep) -> dict:
    deadline = time.monotonic() + timeout_seconds
    while time.monotonic() < deadline:
        claim = server.ok(server.api("GET", f"/claims/{claim_id}"))
        kinds = {item.get("kind") for item in claim.get("events", [])}
        if claim.get("status") == "auto_resolved" and {"dispatched", "agent_started", "auto_resolved"} <= kinds:
            return claim
        if claim.get("status") in {"human_triage", "closed"}:
            break
        sleeper(min(5, max(1, deadline - time.monotonic())))
    raise DrillError(f"Claim {claim_id} did not reach auto_resolved with an agent run in time")


def confirm_replay_interactively(args, blob_name: str, event_id: str, claim_id: str) -> bool:
    if args.confirm_replay:
        return True
    if not sys.stdin.isatty():
        print("No interactive terminal; preview complete and replay skipped. Re-run with --confirm-replay.")
        return False
    answer = input(f"Replay only event {event_id} for {claim_id} from {blob_name}? [y/N] ")
    return answer.strip().lower() in {"y", "yes"}


def restore_messaging(config: dict, state: dict) -> list[str]:
    errors = []
    if state.get("queue_touched"):
        try:
            raw = run_az(
                "servicebus", "queue", "show",
                "--resource-group", config["resource_group"],
                "--namespace-name", config["namespace"],
                "--name", config["queue"],
                "-o", "json",
            )
            status = json.loads(raw).get("status")
            if status != "Active":
                run_az(
                    "servicebus", "queue", "update",
                    "--resource-group", config["resource_group"],
                    "--namespace-name", config["namespace"],
                    "--name", config["queue"],
                    "--status", "Active",
                    "--only-show-errors",
                    "-o", "none",
                )
                raw = run_az(
                    "servicebus", "queue", "show",
                    "--resource-group", config["resource_group"],
                    "--namespace-name", config["namespace"],
                    "--name", config["queue"],
                    "-o", "json",
                )
                if json.loads(raw).get("status") != "Active":
                    raise DrillError("Service Bus queue did not return to Active")
            state["queue_touched"] = False
        except Exception as exc:
            errors.append(f"queue restore: {exc}")

    if state.get("retry_touched"):
        try:
            current = subscription_json(config["topic_id"])
            attempts = ((current.get("retryPolicy") or {}).get("maxDeliveryAttempts"))
            if attempts != state["original_attempts"]:
                run_az(
                    "eventgrid", "event-subscription", "update",
                    "--source-resource-id", config["topic_id"],
                    "--name", "to-triage-events",
                    "--set", f"retryPolicy.maxDeliveryAttempts={state['original_attempts']}",
                    "--only-show-errors",
                    "-o", "none",
                )
                updated = subscription_json(config["topic_id"])
                if ((updated.get("retryPolicy") or {}).get("maxDeliveryAttempts")
                        != state["original_attempts"]):
                    raise DrillError("Event Grid retry policy did not return to its original value")
            state["retry_touched"] = False
        except Exception as exc:
            errors.append(f"retry policy restore: {exc}")
    return errors


def restore_operator_rule(config: dict, state: dict) -> list[str]:
    if not state.get("operator_rule_add_attempted"):
        return []
    try:
        raw = run_az(
            "storage", "account", "show",
            "--resource-group", config["resource_group"],
            "--name", config["storage_account"],
            "-o", "json",
        )
        current_rules = ((json.loads(raw).get("networkRuleSet") or {}).get("ipRules") or [])
        initial_rules = state.get("original_ip_rules") or []
        requested = state["operator_ip"]
        if not network_rule_covers(initial_rules, requested) and network_rule_covers(current_rules, requested):
            run_az(
                "storage", "account", "network-rule", "remove",
                "--resource-group", config["resource_group"],
                "--account-name", config["storage_account"],
                "--ip-address", requested,
                "--only-show-errors",
                "-o", "none",
            )
            raw = run_az(
                "storage", "account", "show",
                "--resource-group", config["resource_group"],
                "--name", config["storage_account"],
                "-o", "json",
            )
            remaining = ((json.loads(raw).get("networkRuleSet") or {}).get("ipRules") or [])
            if network_rule_covers(remaining, requested):
                raise DrillError("Temporary operator firewall rule is still present")
        state["operator_rule_add_attempted"] = False
        return []
    except Exception as exc:
        return [f"operator firewall rule restore: {exc}"]


def make_report_path(environment: str) -> Path:
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    safe_environment = re.sub(r"[^A-Za-z0-9_-]", "_", environment)
    return ROOT / "results" / f"dlq-drill-{safe_environment}-{stamp}.json"


def save_report(report: dict, path: Path) -> None:
    path.parent.mkdir(exist_ok=True)
    report["completed_at"] = datetime.now(timezone.utc).isoformat()
    path.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")


def run_drill(args) -> dict:
    report = {
        "environment": args.environment,
        "status": "in_progress",
        "replay_requested": bool(args.confirm_replay),
    }
    report_path = make_report_path(args.environment)
    config: dict = {}
    state: dict = {}
    failure: Exception | None = None
    try:
        values = load_azd_environment(args.environment)
        subscription = run_az("account", "show", "-o", "json")
        active_subscription = json.loads(subscription).get("id", "").lower()
        if active_subscription != values["AZURE_SUBSCRIPTION_ID"].lower():
            raise DrillError("Active Azure subscription does not match the selected azd environment")

        rg_raw = run_az("group", "show", "--name", values["AZURE_RESOURCE_GROUP"], "-o", "json")
        resource_group = json.loads(rg_raw)
        validate_disposable_environment(
            args.environment, args.confirm_disposable_environment, values, resource_group
        )

        ids = {
            "topic_id": values["EVENT_GRID_TOPIC_ID"],
            "queue_id": values["SERVICE_BUS_QUEUE_ID"],
            "container_id": values["EVENT_GRID_DLQ_CONTAINER_ID"],
        }
        scopes = {key: resource_scope(value) for key, value in ids.items()}
        if any(scope != scopes["topic_id"] for scope in scopes.values()):
            raise DrillError("Event Grid, Service Bus, and DLQ resources must share this subscription and resource group")
        if scopes["topic_id"] != (
            values["AZURE_SUBSCRIPTION_ID"].lower(), values["AZURE_RESOURCE_GROUP"].lower()
        ):
            raise DrillError("azd resource IDs do not match the selected subscription and resource group")
        storage_id = account_from_container_id(ids["container_id"])
        if not ids["topic_id"].lower().split("/providers/", 1)[-1].startswith("microsoft.eventgrid/topics/"):
            raise DrillError("EVENT_GRID_TOPIC_ID is not an Event Grid topic resource ID")
        if not ids["queue_id"].lower().split("/providers/", 1)[-1].startswith("microsoft.servicebus/namespaces/"):
            raise DrillError("SERVICE_BUS_QUEUE_ID is not a Service Bus resource ID")
        if not storage_id.lower().split("/providers/", 1)[-1].startswith("microsoft.storage/storageaccounts/"):
            raise DrillError("EVENT_GRID_DLQ_CONTAINER_ID is not a Storage account resource ID")
        if not ids["container_id"].lower().endswith("/blobservices/default/containers/eventgrid-deadletters"):
            raise DrillError("EVENT_GRID_DLQ_CONTAINER_ID is not the accelerator's DLQ container")
        if resource_scope(storage_id) != scopes["topic_id"]:
            raise DrillError("DLQ storage account is outside the selected disposable environment")
        match = re.search(r"/namespaces/([^/]+)/queues/([^/]+)$", ids["queue_id"], re.I)
        if not match:
            raise DrillError("SERVICE_BUS_QUEUE_ID is not a Service Bus queue resource ID")

        config.update({
            "environment": args.environment,
            "resource_group": values["AZURE_RESOURCE_GROUP"],
            "subscription_id": values["AZURE_SUBSCRIPTION_ID"],
            "topic_id": ids["topic_id"],
            "queue_id": ids["queue_id"],
            "container_id": ids["container_id"],
            "storage_id": storage_id,
            "storage_account": values["EVENT_GRID_DLQ_STORAGE_ACCOUNT_NAME"],
            "namespace": match.group(1),
            "queue": match.group(2),
            "api_url": values["API_URL"].rstrip("/"),
        })
        if not config["api_url"].startswith("https://"):
            raise DrillError("API_URL must be an HTTPS endpoint")
        if config["storage_account"].lower() != storage_id.rsplit("/", 1)[-1].lower():
            raise DrillError("DLQ storage account name does not match its container resource ID")

        topic = json.loads(run_az("eventgrid", "topic", "show", "--ids", config["topic_id"], "-o", "json"))
        queue_raw = run_az(
            "servicebus", "queue", "show",
            "--resource-group", config["resource_group"],
            "--namespace-name", config["namespace"],
            "--name", config["queue"],
            "-o", "json",
        )
        queue = json.loads(queue_raw)
        require_queue_idle(queue)
        sub = subscription_json(config["topic_id"])
        verify_subscription(sub, config["queue_id"], config["storage_id"])
        retry = sub.get("retryPolicy") or {}
        original_attempts = retry.get("maxDeliveryAttempts")
        if not isinstance(original_attempts, int) or original_attempts < 1:
            raise DrillError("Could not determine the current Event Grid maxDeliveryAttempts")
        state["original_attempts"] = original_attempts
        config["original_attempts"] = original_attempts

        storage_raw = run_az(
            "storage", "account", "show",
            "--resource-group", config["resource_group"],
            "--name", config["storage_account"],
            "-o", "json",
        )
        storage = json.loads(storage_raw)
        network = storage.get("networkRuleSet") or {}
        if storage.get("publicNetworkAccess") != "Enabled":
            raise DrillError("DLQ storage public network access is disabled; run from an approved private network")
        if str(network.get("defaultAction", "")).lower() != "deny":
            raise DrillError("DLQ storage must retain its default-deny firewall")
        bypass = network.get("bypass") or []
        if isinstance(bypass, str):
            bypass = [item.strip() for item in bypass.split(",")]
        if not any(item.lower() == "azureservices" for item in bypass):
            raise DrillError("DLQ storage must retain the AzureServices trusted-services bypass")
        if storage.get("allowSharedKeyAccess") is not False or storage.get("allowBlobPublicAccess") is not False:
            raise DrillError("DLQ storage must keep shared-key and public Blob access disabled")

        state["original_ip_rules"] = network.get("ipRules") or []
        if args.operator_ip:
            state["operator_ip"] = validate_operator_ip(args.operator_ip)
            if network_rule_covers(state["original_ip_rules"], state["operator_ip"]):
                print("Approved operator IP is already covered by an existing firewall rule; it will be preserved.")
            else:
                if network_rules_overlap(state["original_ip_rules"], state["operator_ip"]):
                    raise DrillError(
                        "--operator-ip overlaps an existing firewall range; refusing to widen or alter it"
                    )
                state["operator_rule_add_attempted"] = True
                report["temporary_operator_rule"] = True
                run_az(
                    "storage", "account", "network-rule", "add",
                    "--resource-group", config["resource_group"],
                    "--account-name", config["storage_account"],
                    "--ip-address", state["operator_ip"],
                    "--only-show-errors",
                    "-o", "none",
                )
        report["temporary_operator_rule"] = bool(report.get("temporary_operator_rule", False))

        replay = load_replay_module()
        # Listing also verifies that the current operator has Entra data-plane access from this network.
        existing_blobs = set()
        access_error = None
        for attempt in range(1, 7):
            try:
                existing_blobs = set(list_blob_names(config["storage_account"]))
                access_error = None
                break
            except DrillError as exc:
                access_error = exc
                if attempt < 6 and state.get("operator_rule_add_attempted"):
                    time.sleep(10)
        if access_error:
            raise DrillError(
                f"Cannot access the DLQ container using Entra auth: {access_error}. "
                "Check both prerequisites: Storage Blob Data Reader on the DLQ container for your signed-in identity "
                "(RBAC can take a few minutes to apply), and a network path (--operator-ip with an approved narrow "
                "IPv4 range, or run from its approved network). The Azure CLI reports both cases as network rules."
            ) from access_error

        if topic.get("identity", {}).get("principalId") is None:
            raise DrillError("Event Grid topic has no system-assigned identity")

        server = load_console_server(values)
        report["original_retry_max_attempts"] = original_attempts
        if original_attempts != 1:
            state["retry_touched"] = True
            run_az(
                "eventgrid", "event-subscription", "update",
                "--source-resource-id", config["topic_id"],
                "--name", "to-triage-events",
                "--set", "retryPolicy.maxDeliveryAttempts=1",
                "--only-show-errors",
                "-o", "none",
            )
        state["queue_touched"] = True
        run_az(
            "servicebus", "queue", "update",
            "--resource-group", config["resource_group"],
            "--namespace-name", config["namespace"],
            "--name", config["queue"],
            "--status", "SendDisabled",
            "--only-show-errors",
            "-o", "none",
        )

        claim_ids = server.submit("s1_glass_clean")
        if len(claim_ids) != 1:
            raise DrillError("The synthetic clean-glass scenario did not create exactly one claim")
        claim_id = claim_ids[0]
        event_id = event_id_for_claim(server, claim_id)
        report.update({"claim_id": claim_id, "event_id": event_id})
        deadline = replay_deadline(server, server.ok(server.api("GET", f"/claims/{claim_id}")))
        dlq_wait = int(min(args.timeout_seconds, deadline - time.time()))
        if dlq_wait < 60:
            raise DrillError("The claim SLA leaves no time to dead-letter and replay; raise sla_minutes first")
        print(f"Injected synthetic claim {claim_id}; waiting for Event Grid to dead-letter event {event_id}.")
        blob_name, original_event, clean_events = find_drill_blob(
            replay, config["storage_account"], existing_blobs, event_id, claim_id, dlq_wait
        )
        report.update({
            "blob_name": blob_name,
            "deadletter_reason": original_event.get("deadletterreason"),
            "last_delivery_outcome": original_event.get("lastdeliveryoutcome"),
            "delivery_attempts": original_event.get("deliveryattempts"),
            "cloud_event_ids": [event["id"] for event in clean_events],
            "previewed": True,
        })
        print("DLQ preview:")
        print(f"  Blob: {blob_name}")
        print(f"  Reason: {original_event.get('deadletterreason', 'not included')}")
        print(f"  Last delivery outcome: {original_event.get('lastdeliveryoutcome', 'not included')}")
        print(f"  Event: {clean_events[0]['id']} {clean_events[0]['type']} {clean_events[0]['subject']}")

        cleanup_errors = restore_messaging(config, state)
        if cleanup_errors:
            raise DrillError("; ".join(cleanup_errors))
        confirmed = confirm_replay_interactively(args, blob_name, event_id, claim_id)
        if not confirmed:
            report["status"] = "preview_only"
            print("Replay was not confirmed. Queue and retry policy are restored; source blob remains in the DLQ.")
        else:
            require_replayable(server, claim_id, deadline)
            endpoint = replay.topic_endpoint(config["topic_id"])
            token = run_az(
                "account", "get-access-token",
                "--resource", "https://eventgrid.azure.net",
                "--query", "accessToken",
                "-o", "tsv",
            )
            if not token:
                raise DrillError("Azure CLI returned an empty Event Grid access token")
            http_status = replay.publish_events(endpoint, token, clean_events)
            if not 200 <= http_status < 300:
                raise DrillError(f"Event Grid returned unexpected HTTP status {http_status}")
            report["eventgrid_http_status"] = http_status
            claim = wait_for_claim(server, claim_id, args.timeout_seconds)
            report.update({
                "claim_status": claim.get("status"),
                "agent_runs": sum(item.get("kind") == "agent_started" for item in claim.get("events", [])),
                "source_blob_retained": blob_name in set(list_blob_names(config["storage_account"])),
            })
            if not report["source_blob_retained"]:
                raise DrillError("The source dead-letter blob was not retained after replay")
            report["status"] = "passed"
            print(f"Recovery verified: {claim_id} reached {claim['status']}; source DLQ blob retained.")
    except Exception as exc:
        failure = exc
        report.update({"status": "failed", "error": str(exc)})
    finally:
        cleanup_errors = []
        if config:
            cleanup_errors.extend(restore_messaging(config, state))
            cleanup_errors.extend(restore_operator_rule(config, state))
        report["cleanup_errors"] = cleanup_errors
        if cleanup_errors:
            report["status"] = "cleanup_failed"
            message = "; ".join(cleanup_errors)
            report["error"] = f"{report.get('error', '')} Cleanup failure: {message}".strip()
            if failure is None:
                failure = DrillError(message)
        try:
            report["report_path"] = str(report_path)
            save_report(report, report_path)
            print(f"Drill report: {report_path}")
        except Exception as exc:
            if failure is None:
                failure = DrillError(f"Could not save the drill report: {exc}")
            else:
                report["report_write_error"] = str(exc)
        if failure is None:
            report["cleanup_errors"] = []
    if failure:
        raise failure
    return report


def parse_args(argv: list[str] | None = None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--environment", required=True, help="exact azd environment to use")
    parser.add_argument(
        "--confirm-disposable-environment",
        required=True,
        metavar="NAME",
        help="must exactly match --environment; the resource group must also carry allow-dlq-drill=true",
    )
    parser.add_argument("--confirm", action="store_true", help="authorize synthetic failure injection")
    parser.add_argument(
        "--confirm-replay",
        action="store_true",
        help="authorize replay after preview without an interactive prompt",
    )
    parser.add_argument(
        "--operator-ip",
        help="approved IPv4 address or narrow CIDR to allow temporarily through the DLQ firewall",
    )
    parser.add_argument("--timeout-seconds", type=int, default=900, help="maximum wait for DLQ and claim outcome")
    args = parser.parse_args(argv)
    if not args.confirm:
        parser.error("--confirm is required to inject the synthetic failure")
    if args.timeout_seconds < 60 or args.timeout_seconds > 3600:
        parser.error("--timeout-seconds must be between 60 and 3600")
    if args.operator_ip:
        try:
            args.operator_ip = validate_operator_ip(args.operator_ip)
        except DrillError as exc:
            parser.error(str(exc))
    return args


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    try:
        report = run_drill(args)
    except Exception as exc:
        print(f"DLQ drill failed: {exc}", file=sys.stderr)
        return 1
    return 0 if report.get("status") in {"passed", "preview_only"} else 1


if __name__ == "__main__":
    raise SystemExit(main())
