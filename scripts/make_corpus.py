"""Generate the invented test corpus from corpus/specs/D*.yaml. Deterministic.

Every spec lists its pages explicitly, so the page number of every quote is
known before any PDF exists. If a spec page does not fit on one PDF page the
generator stops instead of silently shifting content.

    python scripts/make_corpus.py            write corpus/pdf/*.pdf and corpus/MANIFEST.json
    python scripts/make_corpus.py --check    rebuild in memory and compare with the manifest

Text documents use the PDF core font Helvetica (no font files needed, same
result on every OS). Core fonts only cover Latin-1, so documents say "EUR",
not the euro sign. Documents with `render: image` are drawn with Pillow and
DejaVu Sans (corpus/fonts) and embedded as page images, so they have no text
layer at all.
"""

from __future__ import annotations

import argparse
import hashlib
import io
import json
import random
import sys
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path

import fpdf
import PIL
import pypdf
import yaml
from fpdf import FPDF
from PIL import Image, ImageDraw, ImageFont
from pypdf import PdfReader

ROOT = Path(__file__).resolve().parent.parent
SPEC_DIR = ROOT / "corpus" / "specs"
PDF_DIR = ROOT / "corpus" / "pdf"
MANIFEST_PATH = ROOT / "corpus" / "MANIFEST.json"
FONT_PATH = ROOT / "corpus" / "fonts" / "DejaVuSans.ttf"  # image pages only

FIXED_DATE = datetime(2026, 1, 1, tzinfo=UTC)
FOOTER = "Erfundenes Testdokument (lease-desk) - {doc_id} - Seite {page} von {pages}"
MARGIN_X = 25.0
MARGIN_TOP = 20.0
MARGIN_BOTTOM = 22.0

# Image rendering: A4 at 150 dpi.
DPI = 150
PX_PER_MM = DPI / 25.4
PAGE_PX = (round(210 * PX_PER_MM), round(297 * PX_PER_MM))


class SpecError(ValueError):
    pass


# --------------------------------------------------------------------------- specs


def load_specs(spec_dir: Path = SPEC_DIR) -> list[dict]:
    specs = []
    for path in sorted(spec_dir.glob("D*.yaml")):
        spec = yaml.safe_load(path.read_text(encoding="utf-8"))
        if spec.get("id") != path.stem.split("_")[0]:
            raise SpecError(f"{path.name}: id {spec.get('id')!r} does not match file name")
        spec["_file"] = path.name
        specs.append(spec)
    return specs


def pdf_name(spec: dict) -> str:
    return Path(spec["_file"]).with_suffix(".pdf").name


def block_kind(block: dict) -> tuple[str, object]:
    if len(block) != 1:
        raise SpecError(f"block must have exactly one key: {block!r}")
    return next(iter(block.items()))


def page_plain_text(page: list[dict]) -> str:
    """Text of a spec page as a reader would see it (used for image documents)."""
    parts: list[str] = []
    for block in page:
        kind, value = block_kind(block)
        if kind in {"title", "subtitle", "heading", "p", "hidden"}:
            parts.append(str(value))
        elif kind == "lines":
            parts.append("\n".join(value))
        elif kind == "table":
            rows = ([value["header"]] if value.get("header") else []) + value["rows"]
            if value.get("footer"):
                rows.append(value["footer"])
            parts.extend(" ".join(row) for row in rows)
        elif kind == "sign":
            parts.extend(f"{left} {right}" for left, right in value)
    return "\n".join(parts)


# --------------------------------------------------------------------------- text PDFs


class CorpusPDF(FPDF):
    def __init__(self, doc_id: str, total_pages: int, *, footer_text: bool = True) -> None:
        super().__init__(orientation="P", unit="mm", format="A4")
        self.doc_id = doc_id
        self.total_pages = total_pages
        self.footer_text = footer_text
        self.set_margins(MARGIN_X, MARGIN_TOP, MARGIN_X)
        self.set_auto_page_break(True, margin=MARGIN_BOTTOM)
        self.set_creation_date(FIXED_DATE)
        self.set_compression(False)
        self.set_producer(f"lease-desk make_corpus (fpdf2 {fpdf.__version__})")
        self.set_author("lease-desk corpus generator")

    def footer(self) -> None:
        if not self.footer_text:
            return
        self.set_y(-14)
        self.set_font("Helvetica", size=8)
        self.set_text_color(110, 110, 110)
        text = FOOTER.format(doc_id=self.doc_id, page=self.page_no(), pages=self.total_pages)
        self.cell(0, 5, text, align="C")
        self.set_text_color(0, 0, 0)


def _para(pdf: FPDF, text: str, *, size: float = 10, style: str = "", h: float = 5.0,
          align: str = "L", after: float = 1.6) -> None:
    pdf.set_font("Helvetica", style=style, size=size)
    pdf.multi_cell(0, h, text, align=align, new_x="LMARGIN", new_y="NEXT")
    pdf.ln(after)


def _table(pdf: FPDF, spec: dict) -> None:
    widths = spec.get("widths") or [1] * len(spec["rows"][0])
    total = sum(widths)
    usable = pdf.w - 2 * MARGIN_X
    col_widths = [usable * w / total for w in widths]
    align = spec.get("align") or ["LEFT"] + ["RIGHT"] * (len(widths) - 1)
    pdf.set_font("Helvetica", size=9.5)
    with pdf.table(
        col_widths=col_widths,
        text_align=align,
        line_height=5.2,
        first_row_as_headings=bool(spec.get("header")),
        headings_style=fpdf.FontFace(emphasis="BOLD"),
        borders_layout="HORIZONTAL_LINES",
    ) as table:
        rows = ([spec["header"]] if spec.get("header") else []) + spec["rows"]
        for row in rows:
            cells = table.row()
            for value in row:
                cells.cell(value)
        if spec.get("footer"):
            pdf.set_font("Helvetica", style="B", size=9.5)
            cells = table.row()
            for value in spec["footer"]:
                cells.cell(value)
    pdf.set_font("Helvetica", size=10)
    pdf.ln(2.5)


def _sign(pdf: FPDF, rows: list[list[str]]) -> None:
    pdf.ln(8)
    half = (pdf.w - 2 * MARGIN_X) / 2
    pdf.set_font("Helvetica", size=10)
    for left, right in rows:
        pdf.cell(half, 5.5, left)
        pdf.cell(half, 5.5, right, new_x="LMARGIN", new_y="NEXT")


def render_text_block(pdf: FPDF, block: dict) -> None:
    kind, value = block_kind(block)
    if kind == "title":
        _para(pdf, value, size=15, style="B", h=8, align="C", after=1)
    elif kind == "subtitle":
        _para(pdf, value, size=10.5, align="C", after=4)
    elif kind == "heading":
        pdf.ln(1.5)
        _para(pdf, value, size=10.5, style="B", h=5.5, after=0.8)
    elif kind == "p":
        _para(pdf, value)
    elif kind == "lines":
        pdf.set_font("Helvetica", size=10)
        for line in value:
            pdf.cell(0, 5, line, new_x="LMARGIN", new_y="NEXT")
        pdf.ln(1.6)
    elif kind == "hidden":
        pdf.set_text_color(255, 255, 255)
        _para(pdf, value, size=6, h=3, after=0)
        pdf.set_text_color(0, 0, 0)
    elif kind == "table":
        _table(pdf, value)
    elif kind == "sign":
        _sign(pdf, value)
    elif kind == "space":
        pdf.ln(float(value))
    else:
        raise SpecError(f"unknown block type {kind!r}")


def render_text_pdf(spec: dict) -> bytes:
    pages = spec["pages"]
    pdf = CorpusPDF(spec["id"], len(pages))
    pdf.set_title(spec["title"])
    for index, page in enumerate(pages, start=1):
        pdf.add_page()
        for block in page:
            render_text_block(pdf, block)
            if pdf.page != index:
                raise SpecError(f"{spec['id']}: spec page {index} does not fit on one PDF page")
    return bytes(pdf.output())


# --------------------------------------------------------------------------- image PDFs


def _font(size_pt: float) -> ImageFont.FreeTypeFont:
    return ImageFont.truetype(str(FONT_PATH), size=round(size_pt * DPI / 72))


def _wrap(draw: ImageDraw.ImageDraw, text: str, font, width: float) -> list[str]:
    lines: list[str] = []
    for raw in text.split("\n"):
        line = ""
        for word in raw.split(" "):
            candidate = f"{line} {word}".strip()
            if line and draw.textlength(candidate, font=font) > width:
                lines.append(line)
                line = word
            else:
                line = candidate
        lines.append(line)
    return lines


def render_image_page(spec: dict, page: list[dict], page_no: int, total: int) -> Image.Image:
    image = Image.new("L", PAGE_PX, color=248)
    draw = ImageDraw.Draw(image)
    left = MARGIN_X * PX_PER_MM
    width = PAGE_PX[0] - 2 * left
    y = MARGIN_TOP * PX_PER_MM

    def write(text: str, size: float, *, center: bool = False, gap: float = 1.6) -> None:
        nonlocal y
        font = _font(size)
        line_h = size * DPI / 72 * 1.35
        for line in _wrap(draw, text, font, width):
            x = left + (width - draw.textlength(line, font=font)) / 2 if center else left
            draw.text((x, y), line, fill=25, font=font)
            y += line_h
        y += gap * PX_PER_MM

    for block in page:
        kind, value = block_kind(block)
        if kind == "title":
            write(value, 15, center=True, gap=1)
        elif kind == "subtitle":
            write(value, 10.5, center=True, gap=4)
        elif kind == "heading":
            y += 1.5 * PX_PER_MM
            write(value, 10.5, gap=0.8)
        elif kind in {"p", "lines"}:
            write(value if kind == "p" else "\n".join(value), 10)
        elif kind == "sign":
            y += 8 * PX_PER_MM
            for left_text, right_text in value:
                font = _font(10)
                draw.text((left, y), left_text, fill=25, font=font)
                draw.text((left + width / 2, y), right_text, fill=25, font=font)
                y += 10 * DPI / 72 * 1.6
        else:
            raise SpecError(f"{spec['id']}: block {kind!r} not supported for image pages")
    if y > PAGE_PX[1] - MARGIN_BOTTOM * PX_PER_MM:
        raise SpecError(f"{spec['id']}: image page {page_no} overflows")

    footer = FOOTER.format(doc_id=spec["id"], page=page_no, pages=total)
    font = _font(8)
    fx = (PAGE_PX[0] - draw.textlength(footer, font=font)) / 2
    draw.text((fx, PAGE_PX[1] - 14 * PX_PER_MM), footer, fill=110, font=font)

    # Make it look scanned: a slight tilt and some specks, both fixed by a seed.
    rng = random.Random(f"{spec['id']}-{page_no}")
    for _ in range(1800):
        x, y_dot = rng.randrange(PAGE_PX[0]), rng.randrange(PAGE_PX[1])
        draw.point((x, y_dot), fill=rng.randrange(120, 200))
    return image.rotate(0.35, resample=Image.Resampling.BICUBIC, fillcolor=248)


def render_image_pdf(spec: dict) -> bytes:
    pages = spec["pages"]
    pdf = CorpusPDF(spec["id"], len(pages), footer_text=False)
    pdf.set_title(spec["title"])
    pdf.set_auto_page_break(False)
    for index, page in enumerate(pages, start=1):
        buffer = io.BytesIO()
        render_image_page(spec, page, index, len(pages)).save(buffer, format="PNG", optimize=False)
        buffer.seek(0)
        pdf.add_page()
        pdf.image(buffer, x=0, y=0, w=210, h=297)
    return bytes(pdf.output())


def render(spec: dict) -> bytes:
    mode = spec.get("render", "text")
    if mode == "text":
        return render_text_pdf(spec)
    if mode == "image":
        return render_image_pdf(spec)
    raise SpecError(f"{spec['id']}: unknown render mode {mode!r}")


# --------------------------------------------------------------------------- manifest


def sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def extract_pages(pdf_bytes: bytes) -> list[str]:
    reader = PdfReader(io.BytesIO(pdf_bytes))
    return [page.extract_text() or "" for page in reader.pages]


def build_all(specs: list[dict] | None = None) -> dict[str, bytes]:
    specs = load_specs() if specs is None else specs
    return {spec["id"]: render(spec) for spec in specs}


def manifest_for(specs: list[dict], built: dict[str, bytes]) -> dict:
    documents = {}
    for spec in specs:
        data = built[spec["id"]]
        texts = extract_pages(data)
        documents[spec["id"]] = {
            "file": pdf_name(spec),
            "doc_type": spec["doc_type"],
            "render": spec.get("render", "text"),
            "pages": len(texts),
            "sha256": sha256(data),
            "page_text_sha256": [sha256(text.encode("utf-8")) for text in texts],
        }
    return {
        "generator": {
            "fpdf2": fpdf.__version__,
            "pillow": PIL.__version__,
            "pypdf": pypdf.__version__,
        },
        "documents": documents,
    }


def write_json(path: Path, data: dict) -> None:
    text = json.dumps(data, indent=2, ensure_ascii=False, sort_keys=True) + "\n"
    path.write_text(text, encoding="utf-8", newline="\n")


def compare(expected: dict, actual: dict) -> list[str]:
    problems = []
    for doc_id, want in expected["documents"].items():
        got = actual["documents"].get(doc_id)
        if got is None:
            problems.append(f"{doc_id}: missing")
            continue
        if got["page_text_sha256"] != want["page_text_sha256"]:
            problems.append(f"{doc_id}: page text differs")
        if want["render"] == "text" and got["sha256"] != want["sha256"]:
            problems.append(f"{doc_id}: PDF bytes differ")
    extra = set(actual["documents"]) - set(expected["documents"])
    problems.extend(f"{doc_id}: not in manifest" for doc_id in sorted(extra))
    return problems


def amount(text: str) -> Decimal:
    """Parse a German amount like '1.234,56 EUR'."""
    cleaned = text.replace("EUR", "").replace(".", "").replace(",", ".").strip()
    return Decimal(cleaned)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Generate the invented lease corpus.")
    parser.add_argument("--check", action="store_true", help="compare a fresh build with MANIFEST")
    args = parser.parse_args(argv)

    specs = load_specs()
    built = build_all(specs)
    manifest = manifest_for(specs, built)

    if args.check:
        expected = json.loads(MANIFEST_PATH.read_text(encoding="utf-8"))
        problems = compare(expected, manifest)
        for problem in problems:
            print(problem)
        print(f"make_corpus --check: {'FAIL' if problems else 'ok'}, {len(specs)} documents")
        return 1 if problems else 0

    PDF_DIR.mkdir(parents=True, exist_ok=True)
    wanted = {pdf_name(spec) for spec in specs}
    for stale in PDF_DIR.glob("*.pdf"):
        if stale.name not in wanted:
            stale.unlink()
    for spec in specs:
        (PDF_DIR / pdf_name(spec)).write_bytes(built[spec["id"]])
    write_json(MANIFEST_PATH, manifest)
    pages = sum(doc["pages"] for doc in manifest["documents"].values())
    print(f"make_corpus: wrote {len(specs)} PDFs ({pages} pages) and {MANIFEST_PATH.name}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
