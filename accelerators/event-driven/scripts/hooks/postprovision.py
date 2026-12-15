"""azd postprovision hook.

Always: verifies the IaC-declared Event Grid -> Service Bus subscription (with Blob dead-lettering) and, unless
ENABLE_REMINDERS=false, seeds the Foundry Toolbox with the reminder tool for the follow-up diary. The toolbox and the
knowledge base below are Foundry / Search data-plane objects, not ARM resources, which is why they are seeded here
rather than declared in Bicep/Terraform.

GROUNDING_MODE=foundry-iq: builds the Foundry IQ knowledge base on Azure AI Search from src/agent/knowledge/*.md
(index -> searchIndex knowledge source -> knowledge base with minimal reasoning and extractive output). Idempotent:
re-run any time you change the knowledge files (`python scripts/hooks/postprovision.py`).

GROUNDING_MODE=bundled|none: nothing to provision; the agent ships its knowledge in the container.
"""

from __future__ import annotations

import json
import pathlib
import re
import sys

sys.path.insert(0, str(pathlib.Path(__file__).parent))
from _common import azd_set, env, http, log, run, token  # noqa: E402
import egress_policy  # noqa: E402

ROOT = pathlib.Path(__file__).resolve().parents[2]
KNOWLEDGE = ROOT / "src" / "agent" / "knowledge"
API = "2026-10-01"
sys.path.insert(0, str(ROOT / "src" / "agent"))
from knowledge_local import in_force_sections  # noqa: E402  (stdlib-only; same lifecycle rules as bundled retrieval)


def sections(as_of: str | None = None) -> list[dict]:
    """One search document per in-force '## <SECTION-ID> <title>' section, carrying its document's metadata.

    Drafts, not-yet-effective, expired and superseded content is never uploaded, and the stale-section prune
    below then deletes it from the index, so Foundry IQ grounding follows the same lifecycle as bundled retrieval.
    """
    docs = []
    for s in in_force_sections(KNOWLEDGE, as_of):
        sid, (_, _, stitle) = s["section_id"], s["heading"].partition(" ")
        provenance = "; ".join(f"{k} {s[k]}" for k in ("version", "effective") if s[k])
        docs.append({
            "@search.action": "mergeOrUpload",
            "id": re.sub(r"[^A-Za-z0-9_\-=]", "_", sid),
            "section_id": sid,
            "doc_id": s["doc_id"],
            "doc_title": s["title"],
            "section_title": stitle.strip(),
            "content": f"{s['title']} - {sid} {stitle.strip()}\n" + (f"[{s['doc_id']}; {provenance}]\n" if provenance else "")
                       + s["content"],
            "version": s["version"],
            "effective": s["effective"],
            "owner": s["owner"],
            "source_file": s["source"],
        })
    return docs


def stale_ids(search: str, index: str, tok: str, keep: set[str]) -> list[str]:
    """Index document ids that are no longer in the knowledge folder (up to 1000, far above any triage corpus)."""
    code, resp = http("POST", f"{search}/indexes/{index}/docs/search?api-version={API}", tok,
                      {"search": "*", "select": "id", "top": 1000}, retries=3)
    if code >= 300:
        raise SystemExit(f"[hook] listing index documents failed {code}: {resp}")
    return sorted(d["id"] for d in (resp or {}).get("value", []) if d["id"] not in keep)


def verify_event_subscription(e: dict[str, str]) -> None:
    """Check the IaC-declared Event Grid -> Service Bus subscription exists with managed-identity dead-lettering.

    Bicep (modules/eventgrid-subscription.bicep) and Terraform (azurerm_eventgrid_event_subscription.to_queue) own
    it; this is a read-only guard so a broken event path fails the deployment instead of silently dropping events.
    """
    topic = e.get("EVENT_GRID_TOPIC_ID", "")
    name = e.get("EVENT_GRID_SUBSCRIPTION_NAME") or "to-triage-events"
    if not topic:
        raise SystemExit("[hook] EVENT_GRID_TOPIC_ID missing from the azd env; run `azd provision`.")
    raw = run("az", "eventgrid", "event-subscription", "show", "--name", name, "--source-resource-id", topic,
              "-o", "json", check=False)
    sub = json.loads(raw) if raw else {}
    if not sub:
        raise SystemExit(f"[hook] event subscription {name} not found on the topic; it is declared in the IaC. "
                         "Re-run `azd provision` (docs/troubleshooting.md#provisioning).")
    dead_letter = (sub.get("deadLetterWithResourceIdentity") or {}).get("deadLetterDestination") or {}
    state = sub.get("provisioningState")
    if state != "Succeeded" or not dead_letter:
        raise SystemExit(f"[hook] event subscription {name} is {state} with dead-letter destination "
                         f"{dead_letter or 'missing'}; re-run `azd provision` (docs/troubleshooting.md#provisioning).")
    log(f"event subscription {name}: {state}, dead-lettering to {dead_letter.get('blobContainerName', 'blob')}")

def ensure_reminder_toolbox(e: dict[str, str]) -> None:
    """Follow-up diary: a Foundry Toolbox with the built-in reminder_preview tool (preview). Idempotent.

    Sets REMINDER_TOOLBOX_ENDPOINT in the azd env, which azure.yaml passes to the agent. ENABLE_REMINDERS=false
    clears it, and the agent then leaves needs_info claims waiting (the pre-reminder behavior).
    """
    if e.get("ENABLE_REMINDERS", "true").lower() in ("false", "0", "no"):
        azd_set("REMINDER_TOOLBOX_ENDPOINT", "")
        log("ENABLE_REMINDERS=false: no reminder toolbox; needs_info claims wait without follow-ups")
        return
    project = (e.get("AZURE_AI_PROJECT_ENDPOINT") or e.get("FOUNDRY_PROJECT_ENDPOINT", "")).rstrip("/")
    if not project:
        log("no AZURE_AI_PROJECT_ENDPOINT yet; skipping the reminder toolbox")
        return
    name = e.get("REMINDER_TOOLBOX_NAME") or f"tb-{e.get('AGENT_NAME', 'claims-triage')}-reminder"
    tok = token("https://ai.azure.com")
    code, body = http("GET", f"{project}/toolboxes/{name}?api-version=v1", tok)
    version = ((body.get("versions") or {}).get("latest") or {}).get("version") if code == 200 else None
    if not version:
        code, body = http("POST", f"{project}/toolboxes/{name}/versions?api-version=v1", tok, {
            "description": "Follow-up diary for the triage agent: re-invokes it on the same conversation later.",
            "tools": [{"type": "reminder_preview", "name": "schedule_reminder",
                       "description": "Schedule a reminder that re-invokes this agent on this conversation later."}],
        }, retries=6)
        if code >= 300:
            log(f"WARNING: reminder toolbox not created ({code}: {str(body)[:300]}); follow-ups stay off")
            return
        version = body.get("version", "1")
        log(f"created toolbox {name} v{version}")
    url = f"{project}/toolboxes/{name}/mcp?version={version}&api-version=v1"
    azd_set("REMINDER_TOOLBOX_ENDPOINT", url)
    log(f"REMINDER_TOOLBOX_ENDPOINT={url}")


def ensure_knowledge_toolbox(e: dict[str, str]) -> None:
    """GROUNDING_MODE=foundry-iq: a Foundry Toolbox exposing the Foundry IQ knowledge base. Idempotent.

    The toolbox wraps the IaC-declared `kb-<knowledge base>` connection (AgenticIdentityToken, Search audience), so the
    agent calls the knowledge base with its own identity through one governed endpoint. Sets TOOLBOX_ENDPOINT, which
    azure.yaml passes to the agent; the agent falls back to KB_MCP_URL (direct) if the toolbox call fails.
    """
    project = (e.get("AZURE_AI_PROJECT_ENDPOINT") or e.get("FOUNDRY_PROJECT_ENDPOINT", "")).rstrip("/")
    if e.get("GROUNDING_MODE") != "foundry-iq" or not project:
        azd_set("TOOLBOX_ENDPOINT", "")
        return
    connection = f"kb-{e.get('KNOWLEDGE_BASE_NAME') or 'triage-knowledge'}"
    name = e.get("KNOWLEDGE_TOOLBOX_NAME") or f"tb-{e.get('AGENT_NAME', 'claims-triage')}-knowledge"
    tok = token("https://ai.azure.com")
    code, body = http("GET", f"{project}/toolboxes/{name}?api-version=v1", tok)
    version = ((body.get("versions") or {}).get("latest") or {}).get("version") if code == 200 else None
    if not version:
        code, body = http("POST", f"{project}/toolboxes/{name}/versions?api-version=v1", tok, {
            "description": "Foundry IQ policy knowledge base for the triage agent (read-only, agent identity).",
            "tools": [{"type": "mcp", "server_label": "knowledge", "project_connection_id": connection}],
        }, retries=6)
        if code >= 300:
            azd_set("TOOLBOX_ENDPOINT", "")
            log(f"WARNING: knowledge toolbox not created ({code}: {str(body)[:300]}); agent uses KB_MCP_URL directly")
            return
        version = body.get("version", "1")
        log(f"created toolbox {name} v{version} -> connection {connection}")
    url = f"{project}/toolboxes/{name}/mcp?version={version}&api-version=v1"
    azd_set("TOOLBOX_ENDPOINT", url)
    log(f"TOOLBOX_ENDPOINT={url}")


def main() -> int:
    e = env()
    egress_policy.write(e)
    verify_event_subscription(e)
    ensure_reminder_toolbox(e)
    mode = e.get("GROUNDING_MODE", "bundled")
    if mode != "foundry-iq":
        azd_set("TOOLBOX_ENDPOINT", "")
        log(f"GROUNDING_MODE={mode}: no knowledge base to build (agent uses src/agent/knowledge directly).")
        return 0
    search, kb = e["SEARCH_ENDPOINT"].rstrip("/"), e["KNOWLEDGE_BASE_NAME"]
    index, ks = f"{kb}-index", f"{kb}-source"
    tok = token("https://search.azure.com")

    def put(path: str, body: dict) -> None:
        # The deployer's Search roles were just granted; RBAC can take a few minutes to propagate.
        code, resp = http("PUT", f"{search}{path}?api-version={API}", tok, body, retries=12, delay=20)
        if code >= 300:
            raise SystemExit(f"[hook] PUT {path} failed {code}: {resp}")
        log(f"PUT {path} -> {code}")

    put(f"/indexes/{index}", {
        "name": index,
        "fields": [
            {"name": "id", "type": "Edm.String", "key": True, "filterable": True},
            {"name": "section_id", "type": "Edm.String", "filterable": True, "searchable": True},
            {"name": "doc_id", "type": "Edm.String", "filterable": True, "facetable": True},
            {"name": "doc_title", "type": "Edm.String", "searchable": True},
            {"name": "section_title", "type": "Edm.String", "searchable": True},
            {"name": "content", "type": "Edm.String", "searchable": True, "analyzer": "en.microsoft"},
            {"name": "version", "type": "Edm.String", "filterable": True},
            {"name": "effective", "type": "Edm.String", "filterable": True},
            {"name": "owner", "type": "Edm.String", "filterable": True},
            {"name": "source_file", "type": "Edm.String", "filterable": True},
        ],
        "semantic": {
            "defaultConfiguration": "default",
            "configurations": [{"name": "default", "prioritizedFields": {
                "titleField": {"fieldName": "section_title"},
                "prioritizedContentFields": [{"fieldName": "content"}],
                "prioritizedKeywordsFields": [{"fieldName": "doc_title"}]}}],
        },
    })
    docs = sections()
    code, resp = http("POST", f"{search}/indexes/{index}/docs/index?api-version={API}", tok, {"value": docs}, retries=6)
    if code >= 300:
        raise SystemExit(f"[hook] upload failed {code}: {resp}")
    log(f"uploaded {len(docs)} knowledge sections from {KNOWLEDGE.relative_to(ROOT)}")
    stale = stale_ids(search, index, tok, {d["id"] for d in docs})
    if stale:  # e.g. after scripts/select_scenario.py swapped the corpus: drop the previous domain's sections
        code, resp = http("POST", f"{search}/indexes/{index}/docs/index?api-version={API}", tok,
                          {"value": [{"@search.action": "delete", "id": i} for i in stale]}, retries=6)
        if code >= 300:
            raise SystemExit(f"[hook] stale-section delete failed {code}: {resp}")
        log(f"removed {len(stale)} sections no longer in {KNOWLEDGE.relative_to(ROOT)}")
    put(f"/knowledgesources/{ks}", {
        "name": ks, "kind": "searchIndex",
        "description": "Knowledge for the triage agent, one document per section (src/agent/knowledge).",
        "searchIndexParameters": {
            "searchIndexName": index, "semanticConfigurationName": "default",
            "sourceDataFields": [{"name": "section_id"}, {"name": "doc_title"}, {"name": "section_title"},
                                 {"name": "version"}, {"name": "content"}],
        },
    })
    put(f"/knowledgebases/{kb}", {
        "name": kb,
        "description": "Triage knowledge with section IDs for citation. Extractive retrieval; no KB-side LLM.",
        "knowledgeSources": [{"name": ks}],
        "retrievalReasoningEffort": {"kind": "minimal"},
        "outputMode": "extractiveData",
    })
    code, resp = http("POST", f"{search}/knowledgebases/{kb}/retrieve?api-version={API}", tok,
                      {"intents": [{"type": "semantic", "search": "triage routing"}]}, retries=6)
    log(f"knowledge base retrieve smoke test -> {code}")
    ensure_knowledge_toolbox(e)
    return 0 if code < 300 else 1


if __name__ == "__main__":
    sys.exit(main())
