"""Knowledge recency: only in-force documents are searchable or indexed, and every passage carries its provenance."""
import importlib.util
import json
import pathlib

import pytest

import knowledge_local

ROOT = pathlib.Path(__file__).resolve().parents[1]

DOCS = {
    "KB-OLD.md": "id: KB-OLD\nversion: 1\neffective: 2025-01-01",
    "KB-NEW.md": "id: KB-NEW\nversion: 2\neffective: 2026-01-01\nsupersedes: [KB-OLD, KB-KEEP.2]",
    "KB-KEEP.md": "id: KB-KEEP\nversion: 3\neffective: 2025-06-01",
    "KB-DRAFT.md": "id: KB-DRAFT\nstatus: draft\neffective: 2025-01-01",
    "KB-STAGED.md": "id: KB-STAGED\nversion: 4\neffective: 2026-09-01",
    "KB-EXPIRED.md": "id: KB-EXPIRED\neffective: 2025-01-01\nexpires: 2026-03-01",
}


@pytest.fixture
def kb(tmp_path, monkeypatch):
    for name, meta in DOCS.items():
        stem = name[:-3]
        body = "".join(f"## {stem}.{n} Pricing rule {n}\nRate card guidance from {stem}.\n\n" for n in (1, 2))
        (tmp_path / name).write_bytes(f"---\n{meta}\ntitle: {stem}\n---\n{body}".replace("\n", "\r\n").encode())
    monkeypatch.setattr(knowledge_local, "KNOWLEDGE_DIR", tmp_path)
    knowledge_local._corpus.cache_clear()
    yield tmp_path
    knowledge_local._corpus.cache_clear()


def ids(sections):
    return sorted(s["section_id"] for s in sections)


def test_only_in_force_sections_are_returned(kb):
    assert ids(knowledge_local.in_force_sections(kb, "2026-06-01")) == ["KB-KEEP.1", "KB-NEW.1", "KB-NEW.2"]
    # before the new version is effective the old one is still the source of truth, and the expiring doc is live
    assert ids(knowledge_local.in_force_sections(kb, "2025-12-31")) == [
        "KB-EXPIRED.1", "KB-EXPIRED.2", "KB-KEEP.1", "KB-KEEP.2", "KB-OLD.1", "KB-OLD.2"]
    # a staged document goes live on its effective date without a redeploy
    assert "KB-STAGED.1" in ids(knowledge_local.in_force_sections(kb, "2026-09-01"))


def test_search_surfaces_version_and_effective_date(kb):
    hits = knowledge_local.search(["pricing rule rate card guidance"], top=20)
    new = next(h for h in hits if h["content"].startswith("KB-NEW.1"))
    assert new["version"] == "2" and new["effective"] == "2026-01-01"
    assert "[KB-NEW; version 2; effective 2026-01-01]" in new["content"]
    heads = {h["content"].split(" ", 1)[0] for h in hits}
    assert heads.isdisjoint({"KB-OLD.1", "KB-OLD.2", "KB-KEEP.2", "KB-DRAFT.1", "KB-DRAFT.2"})


def test_postprovision_indexes_the_same_in_force_sections(kb, monkeypatch):
    spec = importlib.util.spec_from_file_location("postprovision", ROOT / "scripts" / "hooks" / "postprovision.py")
    postprovision = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(postprovision)
    monkeypatch.setattr(postprovision, "KNOWLEDGE", kb, raising=False)
    indexed = postprovision.sections(as_of="2026-06-01")
    assert len(indexed) == len(knowledge_local.in_force_sections(kb, "2026-06-01")) == 3


def test_foundry_iq_sends_at_most_three_distinct_query_variants(monkeypatch):
    import main

    sent = []
    section_ids = [s["section_id"] for s in knowledge_local.in_force_sections(ROOT / "src" / "agent" / "knowledge")]

    def rpc(_client, _url, _token, method, params, _session, **_kw):
        if method == "tools/list":
            return {"tools": [{"name": "knowledge_base_retrieve"}]}
        if method == "tools/call":
            sent.append(params["arguments"]["query_variants"])
            docs = [{"content": f"{sid} text"} for sid in [section_ids[0], *section_ids[:7]]]
            return {"content": [{"type": "text", "text": json.dumps(docs)}]}
        return {}

    monkeypatch.setattr(main, "TOOLBOX_ENDPOINT", "https://proj/toolboxes/tb/mcp")
    monkeypatch.setattr(main, "KB_TOP", 3)
    monkeypatch.setattr(main, "_cred", type("C", (), {"get_token": lambda self, _s: type("T", (), {"token": "t"})()})())
    monkeypatch.setattr(main, "_mcp_rpc", rpc)
    sections, meta = main.retrieve_foundry_iq(main.Tracer(), ["glass", "glass", " ", "windshield", "deductible", "fraud"])
    assert meta["via"] == "toolbox"
    assert sent == [["glass", "deductible", "fraud"]]
    assert [s["section_id"] for s in sections] == section_ids[:3]


@pytest.mark.parametrize("mode, expected", [("foundry-iq", "/toolboxes/tb-claims-triage-knowledge/mcp?version=1"),
                                            ("bundled", "")])
def test_knowledge_toolbox_wraps_the_kb_connection(monkeypatch, mode, expected):
    spec = importlib.util.spec_from_file_location("postprovision", ROOT / "scripts" / "hooks" / "postprovision.py")
    postprovision = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(postprovision)
    posted, env = [], {}
    monkeypatch.setattr(postprovision, "token", lambda _aud: "t")
    monkeypatch.setattr(postprovision, "azd_set", lambda k, v: env.__setitem__(k, v))
    monkeypatch.setattr(postprovision, "http", lambda method, url, _tok, body=None, retries=0:
                        (404, {}) if method == "GET" else (posted.append(body) or (200, {"version": "1"})))
    postprovision.ensure_knowledge_toolbox({"GROUNDING_MODE": mode, "AZURE_AI_PROJECT_ENDPOINT": "https://proj",
                                            "KNOWLEDGE_BASE_NAME": "triage-knowledge"})
    assert expected in env["TOOLBOX_ENDPOINT"] and (expected or env["TOOLBOX_ENDPOINT"] == "")
    if mode == "foundry-iq":
        assert posted[0]["tools"] == [{"type": "mcp", "server_label": "knowledge",
                                       "project_connection_id": "kb-triage-knowledge"}]
    else:
        assert posted == []
