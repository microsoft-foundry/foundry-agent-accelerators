"""Bounded text and image preparation for record-scoped evidence reads."""

from __future__ import annotations

import base64
from io import BytesIO

from pypdf import PdfReader

MAX_DOCUMENT_PAGES = 10
MAX_PAGE_TEXT_CHARS = 4_000
MAX_DOCUMENT_TEXT_CHARS = 20_000
MAX_IMAGE_BYTES = 5 * 1024 * 1024
IMAGE_TYPES = {"image/jpeg", "image/png"}


def inspect_document(content_type: str, content: bytes, pages: list[int] | None = None) -> dict:
    if content_type in IMAGE_TYPES:
        if pages not in (None, [1]):
            raise ValueError("images have only page 1")
        if len(content) > MAX_IMAGE_BYTES:
            raise ValueError(f"image exceeds the {MAX_IMAGE_BYTES}-byte agent review limit")
        encoded = base64.b64encode(content).decode("ascii")
        return {
            "kind": "image",
            "page_count": 1,
            "pages": [1],
            "image_data_url": f"data:{content_type};base64,{encoded}",
        }

    if content_type != "application/pdf":
        raise ValueError(f"unsupported document content type: {content_type}")

    reader = PdfReader(BytesIO(content), strict=True)
    if reader.is_encrypted and not reader.decrypt(""):
        raise ValueError("encrypted PDFs are not supported")
    page_count = len(reader.pages)
    if pages is not None:
        if not pages or len(pages) > MAX_DOCUMENT_PAGES or any(type(page) is not int or page < 1 for page in pages):
            raise ValueError(f"request 1-{MAX_DOCUMENT_PAGES} valid PDF pages")
        if any(page > page_count for page in pages):
            raise ValueError(f"requested page exceeds the PDF's {page_count}-page length")
        selected_pages = list(dict.fromkeys(pages))
    else:
        selected_pages = list(range(1, min(page_count, MAX_DOCUMENT_PAGES) + 1))

    extracted = []
    remaining = MAX_DOCUMENT_TEXT_CHARS
    truncated = page_count > len(selected_pages)
    for page_number in selected_pages:
        text = reader.pages[page_number - 1].extract_text() or ""
        if len(text) > MAX_PAGE_TEXT_CHARS or len(text) > remaining:
            truncated = True
        text = text[:min(MAX_PAGE_TEXT_CHARS, remaining)]
        extracted.append({"page": page_number, "text": text})
        remaining -= len(text)
        if remaining <= 0:
            break
    if len(extracted) < len(selected_pages):
        truncated = True

    return {
        "kind": "pdf",
        "page_count": page_count,
        "pages": extracted,
        "truncated": truncated,
        "has_searchable_text": any(page["text"].strip() for page in extracted),
    }


def filter_document_citations(citations: list, document_reads: list[dict]) -> tuple[list[dict], list[dict]]:
    read_pages = {
        item["doc_id"]: set(item["pages"])
        for item in document_reads
        if isinstance(item, dict) and isinstance(item.get("doc_id"), str) and isinstance(item.get("pages"), list)
    }
    grounded, ungrounded = [], []
    for citation in citations:
        doc_id = citation.get("doc_id") if isinstance(citation, dict) else None
        page = citation.get("page") if isinstance(citation, dict) else None
        if isinstance(doc_id, str) and type(page) is int and page in read_pages.get(doc_id, set()):
            grounded.append(citation)
        else:
            ungrounded.append({"doc_id": doc_id, "page": page})
    return grounded, ungrounded
