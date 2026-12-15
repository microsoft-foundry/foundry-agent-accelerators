"""Review and explicitly replay one Event Grid dead-letter blob into the configured topic."""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import tempfile
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

EVENT_SOURCE = os.getenv("EVENT_SOURCE", "/contoso/claims")
EVENT_TYPE_PREFIX = os.getenv("EVENT_TYPE_PREFIX", "Contoso.Claims")
CLAIM_ID = re.compile(r"CLM-[A-F0-9]{6}\Z")
ALLOWED_EVENT_TYPES = {f"{EVENT_TYPE_PREFIX}.Submitted", f"{EVENT_TYPE_PREFIX}.ApprovalDecided"}
DEAD_LETTER_FIELDS = {
    "deadletterproperties", "deadletterreason", "deliveryattempts", "lastdeliveryoutcome",
    "publishtime", "lastdeliveryattempttime",
}


def validate_events(payload: object) -> list[dict]:
    """Validate the sample's CloudEvents and remove Event Grid's dead-letter metadata."""
    events = payload if isinstance(payload, list) else [payload]
    if not events or not all(isinstance(item, dict) for item in events):
        raise ValueError("dead-letter blob must contain one or more CloudEvent objects")

    clean = []
    for raw in events:
        event = {key: value for key, value in raw.items() if key.lower() not in DEAD_LETTER_FIELDS}
        data = event.get("data")
        event_id = event.get("id")
        if event.get("specversion") != "1.0" or not isinstance(event_id, str) or not event_id.strip():
            raise ValueError("each event must have CloudEvents 1.0 specversion and a stable id")
        if event.get("source") != EVENT_SOURCE or event.get("type") not in ALLOWED_EVENT_TYPES:
            raise ValueError("event source or type does not belong to this triage topic")
        claim_id = data.get("claimId") if isinstance(data, dict) else None
        if not isinstance(claim_id, str) or not CLAIM_ID.fullmatch(claim_id):
            raise ValueError("event data must contain a valid claimId")
        if event.get("subject") != f"claims/{claim_id}":
            raise ValueError("event subject must match data.claimId")
        if event["type"] == f"{EVENT_TYPE_PREFIX}.ApprovalDecided" and (
            not isinstance(data.get("approvalId"), str) or not data["approvalId"].strip()
        ):
            raise ValueError("approval-resume events must retain their approvalId")
        clean.append(event)
    return clean


def run_az(*args: str) -> str:
    az = shutil.which("az")
    if not az:
        raise RuntimeError("Azure CLI (`az`) is required for Blob download and Entra authentication")
    try:
        result = subprocess.run([az, *args], capture_output=True, text=True, check=False)
    except FileNotFoundError as exc:
        raise RuntimeError("Azure CLI (`az`) is required for Blob download and Entra authentication") from exc
    if result.returncode:
        message = result.stderr.strip() or result.stdout.strip()
        raise RuntimeError(f"Azure CLI command failed ({' '.join(args[:3])}): {message[:800]}")
    return result.stdout.strip()


def download_blob(storage_account: str, container: str, blob_name: str) -> bytes:
    """Download only the specifically named blob using the caller's Entra identity."""
    with tempfile.TemporaryDirectory(prefix="triage-eventgrid-dlq-") as temp:
        path = Path(temp) / "deadletter.json"
        run_az("storage", "blob", "download", "--account-name", storage_account, "--container-name", container,
               "--name", blob_name, "--file", str(path), "--auth-mode", "login", "--overwrite", "true",
               "--only-show-errors", "-o", "none")
        return path.read_bytes()


def topic_endpoint(topic_id: str) -> str:
    endpoint = run_az("eventgrid", "topic", "show", "--ids", topic_id, "--query", "endpoint", "-o", "tsv")
    if not endpoint.startswith("https://"):
        raise RuntimeError("Azure CLI did not return an HTTPS Event Grid topic endpoint")
    return endpoint


def publish_events(endpoint: str, access_token: str, events: list[dict]) -> int:
    parsed = urllib.parse.urlsplit(endpoint)
    query = urllib.parse.parse_qsl(parsed.query, keep_blank_values=True)
    if not any(key.lower() == "api-version" for key, _ in query):
        query.append(("api-version", "2018-01-01"))
    url = urllib.parse.urlunsplit(parsed._replace(query=urllib.parse.urlencode(query)))
    request = urllib.request.Request(
        url,
        data=json.dumps(events, separators=(",", ":")).encode(),
        method="POST",
        headers={
            "Authorization": f"Bearer {access_token}",
            "Content-Type": "application/cloudevents-batch+json; charset=utf-8",
        },
    )
    try:
        with urllib.request.urlopen(request, timeout=30) as response:
            return response.status
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode(errors="replace")[:800]
        raise RuntimeError(f"Event Grid rejected replay ({exc.code}): {detail}; the DLQ blob was retained") from exc
    except urllib.error.URLError as exc:
        raise RuntimeError(f"Event Grid replay request failed: {exc.reason}; the DLQ blob was retained") from exc


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--storage-account", required=True)
    parser.add_argument("--container", default="eventgrid-deadletters")
    parser.add_argument("--blob-name", required=True, help="exact blob name from the dead-letter container")
    parser.add_argument("--topic-id", required=True, help="EVENT_GRID_TOPIC_ID for the target azd environment")
    parser.add_argument("--confirm", action="store_true", help="publish the validated event(s); otherwise preview only")
    args = parser.parse_args(argv)

    raw = download_blob(args.storage_account, args.container, args.blob_name)
    try:
        payload = json.loads(raw)
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise SystemExit(f"Invalid JSON in {args.blob_name}: {exc}") from exc
    try:
        events = validate_events(payload)
    except ValueError as exc:
        raise SystemExit(f"Refusing replay: {exc}") from exc

    print(f"Blob: {args.container}/{args.blob_name}")
    print(f"Validated {len(events)} event(s):")
    for event in events:
        print(f"  {event['id']}: {event['type']} {event['subject']}")
    print("CloudEvent IDs are preserved for downstream duplicate detection.")
    if not args.confirm:
        print("Preview only; inspect the events and pass --confirm to replay. The source blob will be retained.")
        return 0

    endpoint = topic_endpoint(args.topic_id)
    token = run_az("account", "get-access-token", "--resource", "https://eventgrid.azure.net",
                   "--query", "accessToken", "-o", "tsv")
    if not token:
        raise SystemExit("Azure CLI returned an empty Event Grid access token")
    status = publish_events(endpoint, token, events)
    print(f"Event Grid accepted {len(events)} event(s) (HTTP {status}); source blob retained for audit.")
    print("Verify the claim audit and dispatcher metrics before replaying another blob.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
