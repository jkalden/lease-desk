"""Phone photos of a contract become an image-only PDF; the text comes later.

A folder of photos is read like this:
    photos/Mietvertrag Halle/IMG_0001.jpg, IMG_0002.jpg, ...   one document, pages in name order
    photos/Nachtrag 1.jpg                                     a one-page document

Each document is written as a PDF whose pages are the photos: turned upright from the
camera's orientation tag, converted to grayscale, at most MAX_SIDE pixels on the long side.
Nothing else from the photo is kept (no EXIF, no location). The PDF has no text layer, so
ingest records its pages as "without text" and `extract` transcribes them with the model,
the same way as a scanned PDF. Values from those pages always go to review.

Pillow reads JPEG, PNG and WebP. HEIC, the iPhone's default format, needs pillow-heif.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path

IMAGE_SUFFIXES = {".jpg", ".jpeg", ".png", ".webp", ".heic", ".heif"}
HEIC_SUFFIXES = {".heic", ".heif"}
MAX_SIDE = 2000  # pixels; enough for small print, keeps a 20-page document well under 32 MB
JPEG_QUALITY = 80
A4_LONG_SIDE_INCH = 11.69
INSTALL_HINT = 'pip install -e ".[photos]"'


class PhotoError(RuntimeError):
    pass


@dataclass(frozen=True)
class PhotoDocument:
    name: str  # becomes the PDF name and the document id
    pages: tuple[Path, ...]

    @property
    def newest_change(self) -> float:
        times = [p.stat().st_mtime for p in self.pages]
        folder = self.pages[0].parent
        if folder.name == self.name:  # a removed photo changes only the folder's time
            times.append(folder.stat().st_mtime)
        return max(times)


def natural_key(path: Path) -> list:
    """IMG_9.jpg before IMG_10.jpg."""
    return [int(part) if part.isdigit() else part
            for part in re.split(r"(\d+)", path.name.lower())]


def _is_image(path: Path) -> bool:
    return path.is_file() and path.suffix.lower() in IMAGE_SUFFIXES


def find_documents(folder: Path) -> list[PhotoDocument]:
    """Every subfolder with photos is one document; every loose photo is one page."""
    folder = Path(folder)
    if not folder.is_dir():
        return []
    documents = []
    for entry in sorted(folder.iterdir(), key=natural_key):
        if entry.is_dir():
            pages = sorted((p for p in entry.iterdir() if _is_image(p)), key=natural_key)
            if pages:
                documents.append(PhotoDocument(entry.name, tuple(pages)))
        elif _is_image(entry):
            documents.append(PhotoDocument(entry.stem, (entry,)))
    names = [d.name.lower() for d in documents]
    doubles = sorted({n for n in names if names.count(n) > 1})
    if doubles:
        raise PhotoError(f"two documents with the same name in {folder}: {', '.join(doubles)}")
    return documents


def _open(path: Path):
    try:
        from PIL import Image, ImageOps
    except ImportError as exc:
        raise PhotoError(f"reading photos needs Pillow: {INSTALL_HINT}") from exc
    if path.suffix.lower() in HEIC_SUFFIXES:
        try:
            import pillow_heif
        except ImportError as exc:
            raise PhotoError(f"{path.name}: HEIC photos need pillow-heif ({INSTALL_HINT}), "
                             "or set the iPhone to save as JPEG") from exc
        pillow_heif.register_heif_opener()
    try:
        with Image.open(path) as raw:
            image = ImageOps.exif_transpose(raw).convert("L")
    except OSError as exc:
        raise PhotoError(f"{path.name}: not a readable image ({exc})") from exc
    image.thumbnail((MAX_SIDE, MAX_SIDE), Image.Resampling.LANCZOS)
    return image


def to_pdf(document: PhotoDocument, target: Path) -> Path:
    """Write the document's photos as one image-only PDF."""
    images = [_open(p) for p in document.pages]
    long_side = max(max(img.size) for img in images)
    target.parent.mkdir(parents=True, exist_ok=True)
    partial = target.with_name(target.name + ".partial")
    images[0].save(partial, "PDF", save_all=True, append_images=images[1:],
                   resolution=long_side / A4_LONG_SIDE_INCH, quality=JPEG_QUALITY)
    partial.replace(target)
    return target


def convert_folder(folder: Path, out_folder: Path) -> list[tuple[PhotoDocument, Path, bool]]:
    """PDFs for all photo documents in `folder`. Returns (document, pdf, written now);
    a PDF newer than all its photos is reused, so its transcription can be kept."""
    results = []
    for document in find_documents(folder):
        target = Path(out_folder) / f"{document.name}.pdf"
        fresh = target.exists() and target.stat().st_mtime >= document.newest_change
        if not fresh:
            to_pdf(document, target)
        results.append((document, target, not fresh))
    return results
