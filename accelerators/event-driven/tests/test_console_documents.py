"""The scenario-neutral simulator renderer: sensible synthetic PDFs and photo sets from pack data."""
import sys
from io import BytesIO
from pathlib import Path

from PIL import Image

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "src" / "console"), str(ROOT / "src" / "agent")]
import documents  # noqa: E402
from document_reading import inspect_document  # noqa: E402

ESTIMATE = {"kind": "pdf", "issuer": "Northwind Collision Center", "title": "Repair estimate", "pages": [
    {"fields": [["Customer", "Chloe Kowalski"]], "table": {"columns": ["Description", "Amount"],
                                                          "rows": [["Bumper", "USD 480.00"]]}},
    {"heading": "Summary", "totals": [["Total", "USD 2,350.00"]], "text": ["Parts subject to availability."]}]}


def test_clean_pdf_has_the_declared_pages_and_an_agent_readable_text_layer():
    content, mime, pages = documents.render(ESTIMATE)
    read = inspect_document(mime, content)
    assert (mime, pages, len(read["pages"])) == ("application/pdf", 2, 2)
    assert "Chloe Kowalski" in read["pages"][0]["text"] and "USD 2,350.00" in read["pages"][1]["text"]
    assert "SYNTHETIC DEMO DOCUMENT" in read["pages"][1]["text"]
    assert documents.render(ESTIMATE) == (content, mime, pages)


def test_scanned_pdf_is_image_only_so_low_confidence_is_believable():
    content, mime, pages = documents.render({**ESTIMATE, "scan": True})
    read = inspect_document(mime, content)
    assert pages == 2 and all(not p["text"].strip() for p in read["pages"])


def test_photo_sets_come_from_pack_assets_and_degrade_to_a_labelled_placeholder(tmp_path):
    Image.new("RGB", (800, 600), (120, 90, 60)).save(tmp_path / "car.jpg")
    content, mime, _ = documents.render({"kind": "photos", "asset": "car.jpg", "count": 9}, assets=tmp_path)
    assert mime == "image/jpeg" and Image.open(BytesIO(content)).width > 800
    missing, mime, _ = documents.render({"kind": "photos", "asset": "nope.jpg", "count": 1}, assets=tmp_path)
    assert mime == "image/jpeg" and Image.open(BytesIO(missing)).size
