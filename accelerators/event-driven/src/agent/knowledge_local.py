"""Bundled knowledge retrieval (GROUNDING_MODE=bundled).

A dependency-free BM25-style keyword search over the markdown files in `knowledge/`, one passage per
`## ` section. It ships the same corpus that the Foundry IQ knowledge base indexes, so the agent stays
grounded and cites sections even when no Azure AI Search service is deployed (cheaper dev and test
environments, and the offline evals). Use GROUNDING_MODE=foundry-iq for production-scale corpora.

Only in-force knowledge is searchable (see `in_force_sections`); scripts/hooks/postprovision.py indexes the same set.
"""

from __future__ import annotations

import math
import pathlib
import re
from datetime import date
from functools import lru_cache

KNOWLEDGE_DIR = pathlib.Path(__file__).with_name("knowledge")
_WORD = re.compile(r"[a-z0-9]{3,}")
_STOP = {"the", "and", "for", "with", "that", "this", "are", "must", "any", "not", "from", "may", "all", "claim", "claims"}
INACTIVE_STATUSES = {"draft", "superseded", "retired", "withdrawn"}


def _tokens(text: str) -> list[str]:
    return [w for w in _WORD.findall(text.lower()) if w not in _STOP]


def parse_front_matter(text: str) -> tuple[dict, str]:
    """Split `---` front matter (flat `key: value`, `[a, b]` lists) from the markdown body."""
    text = text.replace("\r\n", "\n")
    m = re.match(r"---\n(.*?)\n---\n?(.*)", text, re.S)
    if not m:
        return {}, text
    meta: dict = {}
    for key, value in re.findall(r"^(\w+):\s*(.+?)\s*$", m.group(1), re.M):
        value = value.strip().strip("'\"")
        if value.startswith("[") and value.endswith("]"):
            value = [v.strip().strip("'\"") for v in value[1:-1].split(",") if v.strip()]
        meta[key] = value
    return meta, m.group(2)


def _as_list(value) -> list[str]:
    return value if isinstance(value, list) else [value] if value else []


def in_force_sections(folder: pathlib.Path, as_of: str | None = None) -> list[dict]:
    """Every `## <SECTION-ID> Title` passage that is in force on `as_of` (ISO date, default today).

    Front-matter lifecycle fields, all optional:
      status      draft | superseded | retired | withdrawn -> excluded (anything else, or absent, is active)
      effective   ISO date; a document is excluded until this date (stage a new version ahead of time)
      expires     ISO date; a document is excluded from this date
      supersedes  document ids or section ids replaced by this document while it is in force
    Each section carries its document's id, version, effective date and owner so the agent can see them.
    """
    as_of = as_of or date.today().isoformat()
    docs = []
    for path in sorted(folder.glob("*.md")):
        meta, body = parse_front_matter(path.read_text(encoding="utf-8"))
        effective, expires = str(meta.get("effective", "")), str(meta.get("expires", ""))
        if str(meta.get("status", "")).lower() in INACTIVE_STATUSES:
            continue
        if (effective and effective[:10] > as_of) or (expires and expires[:10] <= as_of):
            continue
        docs.append((path, meta, body))
    replaced = {x for _, meta, _ in docs for x in _as_list(meta.get("supersedes"))}
    sections = []
    for path, meta, body in docs:
        doc_id = str(meta.get("id", path.stem))
        if doc_id in replaced:
            continue
        for chunk in re.split(r"(?m)^## ", body)[1:]:
            heading, _, content = chunk.partition("\n")
            heading = heading.strip()
            section_id = heading.split(" ", 1)[0]
            if section_id in replaced:
                continue
            sections.append({"doc_id": doc_id, "title": str(meta.get("title", path.stem)), "source": path.name,
                             "section_id": section_id, "heading": heading, "content": content.strip(),
                             "version": str(meta.get("version", "")), "effective": str(meta.get("effective", ""))[:10],
                             "owner": str(meta.get("owner", ""))})
    return sections


def _provenance(section: dict) -> str:
    parts = [f"{k} {section[k]}" for k in ("version", "effective") if section[k]]
    return f"[{section['doc_id']}; {'; '.join(parts)}]" if parts else ""


def _corpus() -> list[dict]:
    return _corpus_on(date.today().isoformat())


@lru_cache(maxsize=2)  # keyed by date, so a staged document goes live without a restart
def _corpus_on(as_of: str) -> list[dict]:
    docs = []
    for s in in_force_sections(KNOWLEDGE_DIR, as_of):
        provenance = _provenance(s)
        docs.append({"title": s["title"], "source": s["source"], "version": s["version"], "effective": s["effective"],
                     "content": f"{s['heading']}\n{provenance}\n{s['content']}" if provenance else f"{s['heading']}\n{s['content']}",
                     "tokens": _tokens(s["heading"] + " " + s["content"])})
    return docs


_corpus.cache_clear = _corpus_on.cache_clear


def search(queries: list[str], top: int = 6) -> list[dict]:
    docs = _corpus()
    if not docs:
        return []
    n, avg = len(docs), sum(len(d["tokens"]) for d in docs) / len(docs)
    df: dict[str, int] = {}
    for d in docs:
        for w in set(d["tokens"]):
            df[w] = df.get(w, 0) + 1
    scores = [0.0] * n
    for q in queries:
        for w in set(_tokens(q)):
            if w not in df:
                continue
            idf = math.log(1 + (n - df[w] + 0.5) / (df[w] + 0.5))
            for i, d in enumerate(docs):
                tf = d["tokens"].count(w)
                if tf:
                    scores[i] += idf * tf * 2.2 / (tf + 1.2 * (0.25 + 0.75 * len(d["tokens"]) / avg))
    ranked = sorted(range(n), key=lambda i: -scores[i])
    return [{"title": docs[i]["title"], "terms": docs[i]["source"], "content": docs[i]["content"],
             "version": docs[i]["version"], "effective": docs[i]["effective"]}
            for i in ranked[:top] if scores[i] > 0]
