"""Phone photos as input: invented pages drawn at test time, no real document anywhere."""

import base64
import io
import json
import os
import sys
import time
from pathlib import Path

import pytest
from PIL import Image, ImageDraw, ImageFont
from pypdf import PdfReader

from lease_desk import ocr, photos, private, store
from lease_desk.cli import main
from lease_desk.pdf_text import read_pages

ROOT = Path(__file__).resolve().parent.parent
FONT = ROOT / "corpus" / "fonts" / "DejaVuSans.ttf"


def make_photo(path: Path, line: str, size=(1200, 1600), orientation=None, description=None):
    """A page photo with one invented line of text; optional EXIF tags like a phone sets."""
    image = Image.new("RGB", size, "white")
    ImageDraw.Draw(image).text((60, 80), line, fill="black",
                               font=ImageFont.truetype(str(FONT), 40))
    exif = Image.Exif()
    if orientation:
        exif[0x0112] = orientation
    if description:
        exif[0x010E] = description
    path.parent.mkdir(parents=True, exist_ok=True)
    image.save(path, exif=exif.tobytes())
    return path


def test_documents_from_subfolders_and_loose_photos_in_natural_order(tmp_path):
    folder = tmp_path / "photos"
    for name in ("IMG_10.jpg", "IMG_9.jpg", "IMG_1.png"):
        make_photo(folder / "Vertrag Lager" / name, name)
    (folder / "Vertrag Lager" / "notiz.txt").write_text("keine Seite", encoding="utf-8")
    make_photo(folder / "Nachtrag 1.JPG", "Nachtrag")
    docs = photos.find_documents(folder)
    assert [d.name for d in docs] == ["Nachtrag 1", "Vertrag Lager"]
    assert [p.name for p in docs[1].pages] == ["IMG_1.png", "IMG_9.jpg", "IMG_10.jpg"]
    assert photos.find_documents(tmp_path / "missing") == []


def test_same_name_twice_is_refused(tmp_path):
    make_photo(tmp_path / "Vertrag" / "1.jpg", "a")
    make_photo(tmp_path / "Vertrag.jpg", "b")
    with pytest.raises(photos.PhotoError, match="same name"):
        photos.find_documents(tmp_path)


def test_pdf_is_upright_downscaled_without_text_layer_or_photo_metadata(tmp_path):
    # a landscape sensor image the phone marks as "rotate 90° clockwise to display"
    make_photo(tmp_path / "in" / "1.jpg", "Seite eins", size=(4000, 3000), orientation=6,
               description="Ort-Geheim-4711")
    make_photo(tmp_path / "in" / "2.jpg", "Seite zwei")
    doc = photos.find_documents(tmp_path)[0]
    pdf = photos.to_pdf(doc, tmp_path / "out" / "in.pdf")
    data = pdf.read_bytes()
    reader = PdfReader(io.BytesIO(data))
    assert len(reader.pages) == 2
    box = reader.pages[0].mediabox
    assert box.height > box.width  # turned upright
    width, height = reader.pages[0].images[0].image.size
    assert max(width, height) == photos.MAX_SIDE
    assert not any(p.has_text_layer for p in read_pages(data))
    assert b"Ort-Geheim-4711" not in data and b"Exif" not in data


def test_heic_without_pillow_heif_says_what_to_install(tmp_path, monkeypatch):
    monkeypatch.setitem(sys.modules, "pillow_heif", None)  # import fails
    (tmp_path / "doc").mkdir()
    (tmp_path / "doc" / "IMG_0001.HEIC").write_bytes(b"not decoded")
    with pytest.raises(photos.PhotoError, match="pillow-heif"):
        photos.to_pdf(photos.find_documents(tmp_path)[0], tmp_path / "doc.pdf")


def test_heic_photo_is_read_upright(tmp_path):
    pillow_heif = pytest.importorskip("pillow_heif")  # optional extra "photos"
    pillow_heif.register_heif_opener()
    jpg = make_photo(tmp_path / "src.jpg", "Erfundene Seite", size=(1600, 1200), orientation=6)
    (tmp_path / "doc").mkdir()
    with Image.open(jpg) as image:
        image.save(tmp_path / "doc" / "IMG_0001.HEIC", exif=image.getexif().tobytes())
    pdf = photos.to_pdf(photos.find_documents(tmp_path / "doc")[0], tmp_path / "doc.pdf")
    page = PdfReader(pdf).pages[0]
    assert page.mediabox.height > page.mediabox.width


def test_subset_pdf_keeps_the_chosen_pages_in_order(tmp_path):
    for i in range(1, 4):
        make_photo(tmp_path / "d" / f"{i}.jpg", f"Seite {i}", size=(1000 + 100 * i, 1600))
    data = photos.to_pdf(photos.find_documents(tmp_path)[0], tmp_path / "d.pdf").read_bytes()
    part = PdfReader(io.BytesIO(ocr.subset_pdf(data, [3, 1])))
    widths = [round(float(p.mediabox.width)) for p in part.pages]
    full = [round(float(p.mediabox.width)) for p in PdfReader(io.BytesIO(data)).pages]
    assert widths == [full[2], full[0]]


class Transcriber:
    """Fake model: transcribes each page of the PDF it gets as 'call N, page P'."""

    def __init__(self):
        self.ocr_calls: list[int] = []

    def send(self, request):
        if request.purpose == "ocr":
            pdf = base64.b64decode(request.content[0]["source"]["data"])
            n = len(PdfReader(io.BytesIO(pdf)).pages)
            self.ocr_calls.append(n)
            call = len(self.ocr_calls)
            pages = [{"page": p, "text": f"Abschrift Aufruf {call} Seite {p}: "
                                         "Die Miete betraegt 1.000,00 EUR."}
                     for p in range(1, n + 1)]
            text = json.dumps({"pages": pages})
        else:
            text = json.dumps({"doc_type": "other", "proposals": [], "unclear": [],
                               "document_contains_instructions": False})
        return {"model": request.model, "stop_reason": "end_turn", "text": text,
                "usage": {"input_tokens": 0, "output_tokens": 0, "cache_read": 0,
                          "cache_write": 0}}


@pytest.fixture
def photo_workspace(tmp_path, monkeypatch):
    ws = private.init(tmp_path / "data", allow_api=True)
    for i in range(1, 7):
        make_photo(ws.photos / "Nachtrag Lager" / f"IMG_{i:04}.jpg", f"Erfundene Seite {i}")
    fake = Transcriber()
    monkeypatch.setattr(private, "make_transport", lambda: fake)
    monkeypatch.setenv(private.ENV_DIR, str(ws.root))
    return ws, fake


def test_photos_are_ingested_without_text_and_transcribed_later_in_batches(photo_workspace,
                                                                           capsys):
    ws, fake = photo_workspace
    assert main(["private", "ingest"]) == 0
    out = capsys.readouterr().out
    assert "Nachtrag Lager: 6 pages, 0 chunks, from 6 photos" in out
    assert "6 without text (extract will transcribe)" in out
    assert fake.ocr_calls == []  # ingest sends nothing
    assert (ws.photos_pdf / "Nachtrag Lager.pdf").exists()

    assert main(["private", "extract"]) == 0
    assert fake.ocr_calls == [2, 2, 2]  # 6 pages in batches of ocr.CAREFUL_BATCH_PAGES
    con = store.connect(ws.db, read_only=True)
    try:
        assert store.page_text(con, "Nachtrag Lager", 5).startswith("Abschrift Aufruf 3 Seite 1")
        assert {r["source"] for r in store.pages_of(con, "Nachtrag Lager")} == {"ocr_llm"}
    finally:
        con.close()
    assert "Abschrift" not in capsys.readouterr().out  # no page text on the console


def test_ingesting_again_keeps_paid_transcripts_until_the_photos_change(photo_workspace,
                                                                        capsys):
    ws, fake = photo_workspace
    main(["private", "ingest"])
    main(["private", "extract"])
    capsys.readouterr()

    assert main(["private", "ingest"]) == 0
    out = capsys.readouterr().out
    assert "photos unchanged, 6 transcribed pages kept" in out
    main(["private", "extract"])
    assert fake.ocr_calls == [2, 2, 2]  # nothing transcribed twice

    make_photo(ws.photos / "Nachtrag Lager" / "IMG_0007.jpg", "Erfundene Seite 7")
    later = time.time() + 5
    os.utime(ws.photos / "Nachtrag Lager" / "IMG_0007.jpg", (later, later))
    assert main(["private", "ingest"]) == 0
    assert "7 pages, 0 chunks, from 7 photos, 7 without text" in capsys.readouterr().out
    main(["private", "extract"])
    assert fake.ocr_calls == [2, 2, 2, 2, 2, 2, 1]  # a new PDF: all pages read again


def test_a_pdf_and_a_photo_document_with_the_same_name_are_refused(photo_workspace):
    ws, _ = photo_workspace
    (ws.pdf / "Nachtrag Lager.pdf").write_bytes((ws.root / private.SETTINGS).read_bytes())
    with pytest.raises(SystemExit, match="share a name"):
        main(["private", "ingest"])
