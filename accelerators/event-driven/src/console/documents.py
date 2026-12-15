"""Render synthetic evidence files for demo scenarios. Scenario-neutral: packs describe documents as data.

A pack's `console/scenarios.py` may add a `file` spec to any evidence entry; the simulator renders it, declares the
document at intake and uploads the bytes for that `doc_id` (scenarios/README.md#simulated-files). Two kinds:

    {"kind": "pdf", "issuer": "Northwind Collision Center", "issuer_lines": ["12 Main St"], "title": "Repair estimate",
     "scan": False,            # True renders image-only pages (blurred, skewed, no text layer) for "hard to read"
     "pages": [{"heading": "Customer", "fields": [["Name", "Ana Garcia"]],
                "table": {"columns": ["Item", "Amount"], "rows": [["Bumper cover", "USD 480.00"]]},
                "totals": [["Total", "USD 2,350.00"]], "text": ["Paragraph..."]}]}

    {"kind": "photos", "asset": "auto-collision.jpg", "count": 3, "taken": "2026-12-11"}

Photos come from the pack's `console/assets/` folder (copied to src/console/assets/ on activation). One evidence
document is one file, so a set of N photos renders as one JPEG contact sheet of N views. A missing asset renders a
neutral placeholder that says so, never an unrelated picture.
"""

from __future__ import annotations

import hashlib
import json
import random
from io import BytesIO
from pathlib import Path

from PIL import Image, ImageDraw, ImageEnhance, ImageFilter, ImageFont, ImageOps

ASSETS = Path(__file__).parent / "assets"
PAGE_W, PAGE_H, MARGIN = 612, 792, 54
MAX_PHOTOS = 6
# Crop windows (fractions of width/height) give each photo in a set its own framing of the same scene.
_VIEWS = [(0, 0, 1, 1), (0.12, 0.18, 0.88, 0.78), (0.3, 0.35, 1, 0.95), (0, 0.3, 0.7, 0.9), (0.2, 0, 1, 0.6),
          (0.05, 0.1, 0.65, 0.7)]


def render(spec: dict, *, assets: Path = ASSETS) -> tuple[bytes, str, int]:
    """Return (content, mime type, page count) for a file spec."""
    kind = spec.get("kind")
    if kind == "pdf":
        pages = _layout(spec)
        content = _scan_pdf(pages, _seed(spec)) if spec.get("scan") else _text_pdf(pages)
        return content, "application/pdf", len(pages)
    if kind == "photos":
        return _photos(spec, assets), "image/jpeg", 1
    raise ValueError(f"unknown file kind: {kind!r}")


def _seed(spec: dict) -> int:
    return int(hashlib.sha256(json.dumps(spec, sort_keys=True, default=str).encode()).hexdigest()[:8], 16)


# Layout: a list of pages, each a list of drawing ops in PDF points (origin bottom-left).
#   ("text", x, y, size, bold, gray, string) and ("rule", x1, y1, x2, y2)

def _wrap(text: str, size: float, width: float) -> list[str]:
    limit = max(10, int(width / (size * 0.5)))
    lines, line = [], ""
    for word in str(text).split():
        if line and len(line) + 1 + len(word) > limit:
            lines.append(line)
            line = word
        else:
            line = f"{line} {word}".strip()
    return lines + ([line] if line else [])


def _layout(spec: dict) -> list[list[tuple]]:
    out = []
    count = len(spec.get("pages") or [{}])
    for number, page in enumerate(spec.get("pages") or [{}], start=1):
        ops: list[tuple] = []
        y = PAGE_H - MARGIN
        ops.append(("text", MARGIN, y, 16, True, 0.0, spec.get("issuer", "")))
        for line in spec.get("issuer_lines", []):
            y -= 13
            ops.append(("text", MARGIN, y, 9, False, 0.35, line))
        y -= 12
        ops.append(("rule", MARGIN, y, PAGE_W - MARGIN, y))
        y -= 24
        ops.append(("text", MARGIN, y, 14, True, 0.0, spec.get("title", "")))
        if count > 1:
            ops.append(("text", PAGE_W - MARGIN - 70, y, 9, False, 0.35, f"Page {number} of {count}"))
        if page.get("heading"):
            y -= 26
            ops.append(("text", MARGIN, y, 11, True, 0.2, page["heading"]))
        for label, value in page.get("fields", []):
            y -= 16
            ops.append(("text", MARGIN, y, 10, False, 0.35, f"{label}:"))
            ops.append(("text", MARGIN + 130, y, 10, False, 0.0, value))
        if table := page.get("table"):
            columns = table["columns"]
            xs = [MARGIN] + [PAGE_W - MARGIN - 110 * (len(columns) - i) for i in range(1, len(columns))]
            y -= 28
            for x, name in zip(xs, columns):
                ops.append(("text", x, y, 10, True, 0.0, name))
            y -= 6
            ops.append(("rule", MARGIN, y, PAGE_W - MARGIN, y))
            for row in table["rows"]:
                y -= 16
                for x, cell in zip(xs, row):
                    ops.append(("text", x, y, 10, False, 0.0, cell))
            y -= 8
            ops.append(("rule", MARGIN, y, PAGE_W - MARGIN, y))
        for label, value in page.get("totals", []):
            y -= 18
            ops.append(("text", PAGE_W - MARGIN - 220, y, 11, True, 0.0, label))
            ops.append(("text", PAGE_W - MARGIN - 110, y, 11, True, 0.0, value))
        for paragraph in page.get("text", []):
            y -= 10
            for line in _wrap(paragraph, 10, PAGE_W - 2 * MARGIN):
                y -= 14
                ops.append(("text", MARGIN, y, 10, False, 0.0, line))
        ops.append(("text", MARGIN, MARGIN - 18, 8, False, 0.5, "SYNTHETIC DEMO DOCUMENT - not a real record"))
        out.append(ops)
    return out


def _pdf_text(value: str) -> str:
    raw = str(value).encode("latin-1", "replace").decode("latin-1")
    return raw.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")


def _text_pdf(pages: list[list[tuple]]) -> bytes:
    """Minimal PDF 1.4 with Helvetica text, so page text is extractable (the agent's read_document uses it)."""
    objects: list[bytes] = [b"", b"", b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica /Encoding /WinAnsiEncoding >>",
                            b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica-Bold /Encoding /WinAnsiEncoding >>"]
    kids = []
    for ops in pages:
        stream = []
        for op in ops:
            if op[0] == "text":
                _, x, y, size, bold, gray, value = op
                stream.append(f"{gray:.2f} g BT /{'F2' if bold else 'F1'} {size} Tf {x:.1f} {y:.1f} Td "
                              f"({_pdf_text(value)}) Tj ET")
            else:
                _, x1, y1, x2, y2 = op
                stream.append(f"0.6 G 0.7 w {x1:.1f} {y1:.1f} m {x2:.1f} {y2:.1f} l S")
        body = "\n".join(stream).encode("latin-1")
        objects.append(b"<< /Length %d >>\nstream\n" % len(body) + body + b"\nendstream")
        content_ref = len(objects)
        objects.append(b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 %d %d] /Contents %d 0 R "
                       b"/Resources << /Font << /F1 3 0 R /F2 4 0 R >> >> >>" % (PAGE_W, PAGE_H, content_ref))
        kids.append(len(objects))
    objects[0] = b"<< /Type /Catalog /Pages 2 0 R >>"
    objects[1] = b"<< /Type /Pages /Kids [%s] /Count %d >>" % (b" ".join(b"%d 0 R" % k for k in kids), len(kids))
    out = BytesIO()
    out.write(b"%PDF-1.4\n%\xe2\xe3\xcf\xd3\n")
    offsets = []
    for number, body in enumerate(objects, start=1):
        offsets.append(out.tell())
        out.write(b"%d 0 obj\n" % number + body + b"\nendobj\n")
    xref = out.tell()
    out.write(b"xref\n0 %d\n0000000000 65535 f \n" % (len(objects) + 1))
    out.writelines(b"%010d 00000 n \n" % offset for offset in offsets)
    out.write(b"trailer\n<< /Size %d /Root 1 0 R >>\nstartxref\n%d\n%%%%EOF\n" % (len(objects) + 1, xref))
    return out.getvalue()


def _font(size: float, bold: bool = False):
    try:
        return ImageFont.truetype("DejaVuSans-Bold.ttf" if bold else "DejaVuSans.ttf", size)
    except OSError:
        return ImageFont.load_default(size)


def _scan_pdf(pages: list[list[tuple]], seed: int) -> bytes:
    """Image-only pages that look like a poor phone scan: no text layer, so text extraction finds nothing."""
    rng, scale, images = random.Random(seed), 100 / 72, []
    for ops in pages:
        img = Image.new("L", (int(PAGE_W * scale), int(PAGE_H * scale)), 236)
        draw = ImageDraw.Draw(img)
        for op in ops:
            if op[0] == "text":
                _, x, y, size, bold, gray, value = op
                draw.text((x * scale, (PAGE_H - y - size) * scale), str(value), font=_font(size * scale, bold),
                          fill=int(70 + gray * 120))
            else:
                _, x1, y1, x2, y2 = op
                draw.line([(x1 * scale, (PAGE_H - y1) * scale), (x2 * scale, (PAGE_H - y2) * scale)], fill=150)
        img = img.rotate(rng.uniform(-2.5, 2.5), fillcolor=210, resample=Image.BICUBIC)
        img = img.filter(ImageFilter.GaussianBlur(1.6))
        noise = Image.effect_noise(img.size, 22).filter(ImageFilter.GaussianBlur(0.6))
        img = ImageEnhance.Contrast(Image.blend(img, noise, 0.18)).enhance(0.75)
        images.append(img.convert("RGB"))
    out = BytesIO()
    images[0].save(out, "PDF", resolution=100, save_all=True, append_images=images[1:])
    return out.getvalue()


def _placeholder(size: tuple[int, int], label: str) -> Image.Image:
    img = Image.new("RGB", size, (214, 219, 226))
    draw = ImageDraw.Draw(img)
    draw.rectangle([8, 8, size[0] - 9, size[1] - 9], outline=(150, 158, 170), width=3)
    draw.text((24, size[1] // 2 - 20), "Sample photo unavailable", font=_font(22, True), fill=(70, 78, 90))
    draw.text((24, size[1] // 2 + 12), label, font=_font(16), fill=(70, 78, 90))
    return img


def _photos(spec: dict, assets: Path) -> bytes:
    count = max(1, min(int(spec.get("count") or 1), MAX_PHOTOS))
    path = assets / str(spec.get("asset", ""))
    try:
        base = ImageOps.exif_transpose(Image.open(path)).convert("RGB") if spec.get("asset") else None
    except (FileNotFoundError, OSError):
        base = None
    tile_w, tile_h = (360, 480) if (base is None or base.height >= base.width) else (480, 360)
    cols = 1 if count == 1 else 2 if count in (2, 4) else 3
    rows = -(-count // cols)
    gap = 8
    sheet = Image.new("RGB", (cols * tile_w + (cols + 1) * gap, rows * tile_h + (rows + 1) * gap), (24, 26, 30))
    rng = random.Random(_seed(spec))
    for i in range(count):
        if base is None:
            tile = _placeholder((tile_w, tile_h), f"asset: {spec.get('asset') or '(none)'}")
        else:
            l, t, r, b = _VIEWS[i % len(_VIEWS)]
            crop = base.crop((int(l * base.width), int(t * base.height), int(r * base.width), int(b * base.height)))
            tile = ImageOps.fit(crop, (tile_w, tile_h), Image.LANCZOS)
            tile = ImageEnhance.Brightness(tile).enhance(rng.uniform(0.9, 1.08))
        draw = ImageDraw.Draw(tile)
        stamp = f"IMG_{4100 + i + rng.randint(0, 800):04d}  {spec.get('taken', '')}".strip()
        draw.text((10, tile_h - 26), stamp, font=_font(15, True), fill=(255, 170, 40))
        x, y = gap + (i % cols) * (tile_w + gap), gap + (i // cols) * (tile_h + gap)
        sheet.paste(tile, (x, y))
    out = BytesIO()
    sheet.save(out, "JPEG", quality=82, optimize=True)
    return out.getvalue()
