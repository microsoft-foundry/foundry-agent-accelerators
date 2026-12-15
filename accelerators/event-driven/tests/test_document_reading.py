import io

import pytest
from pypdf import PdfWriter
from pypdf.generic import DecodedStreamObject, DictionaryObject, NameObject

from document_reading import (
    MAX_DOCUMENT_TEXT_CHARS,
    MAX_IMAGE_BYTES,
    MAX_PAGE_TEXT_CHARS,
    filter_document_citations,
    inspect_document,
)


def _pdf(texts):
    writer = PdfWriter()
    font = writer._add_object(DictionaryObject({
        NameObject("/Type"): NameObject("/Font"),
        NameObject("/Subtype"): NameObject("/Type1"),
        NameObject("/BaseFont"): NameObject("/Helvetica"),
    }))
    for text in texts:
        page = writer.add_blank_page(width=300, height=300)
        page[NameObject("/Resources")] = DictionaryObject({
            NameObject("/Font"): DictionaryObject({NameObject("/F1"): font}),
        })
        stream = DecodedStreamObject()
        stream.set_data(f"BT /F1 12 Tf 10 100 Td ({text}) Tj ET".encode())
        page[NameObject("/Contents")] = writer._add_object(stream)
    buffer = io.BytesIO()
    writer.write(buffer)
    return buffer.getvalue()


def test_pdf_text_extraction_is_bounded_and_reports_page_numbers():
    result = inspect_document("application/pdf", _pdf(["A" * 5000] * 6))

    assert result["pages"] == [
        {"page": number, "text": "A" * min(MAX_PAGE_TEXT_CHARS, MAX_DOCUMENT_TEXT_CHARS - (number - 1) * MAX_PAGE_TEXT_CHARS)}
        for number in range(1, 6)
    ]
    assert result["truncated"] is True
    assert result["has_searchable_text"] is True


def test_pdf_page_selection_rejects_out_of_range_and_bad_pages():
    content = _pdf(["page one", "page two"])
    assert inspect_document("application/pdf", content, [2])["pages"] == [{"page": 2, "text": "page two"}]
    with pytest.raises(ValueError, match="valid PDF pages"):
        inspect_document("application/pdf", content, [0])
    with pytest.raises(ValueError, match="exceeds"):
        inspect_document("application/pdf", content, [3])


def test_photo_preparation_is_size_bounded():
    inspected = inspect_document("image/png", b"photo")
    assert inspected["pages"] == [1]
    assert inspected["image_data_url"].startswith("data:image/png;base64,")
    with pytest.raises(ValueError, match="review limit"):
        inspect_document("image/png", b"x" * (MAX_IMAGE_BYTES + 1))


def test_only_citations_to_read_document_pages_are_retained():
    citations = [
        {"doc_id": "DOC-1", "page": 2},
        {"doc_id": "DOC-1", "page": 3},
        {"doc_id": "DOC-OTHER", "page": 2},
        {"doc_id": "DOC-1", "page": True},
    ]

    grounded, ungrounded = filter_document_citations(citations, [{"doc_id": "DOC-1", "pages": [1, 2]}])

    assert grounded == [citations[0]]
    assert ungrounded == [
        {"doc_id": "DOC-1", "page": 3},
        {"doc_id": "DOC-OTHER", "page": 2},
        {"doc_id": "DOC-1", "page": True},
    ]
