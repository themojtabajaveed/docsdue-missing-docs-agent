"""Pre-flight classification of an input file, by CONTENT (signature), never by extension or name.
This is the evaluation harness' view of 'supported'. Production intake validation (quarantine, malware scanning, parser isolation) is M3;
this module only decides what the evaluator may hand to a model adapter (the PNG/JPEG/PDF checks are the shared ones in src/intake/formats.py; plain text is accepted here for evaluation only), and why it refused anything else. It never executes or renders active content."""
import pathlib
from dataclasses import dataclass
from intake import formats

MAX_BYTES = 20 * 1024 * 1024          # proposed pilot limits from the build brief: 20 MB per file, 20 PDF pages
MAX_PDF_PAGES = 20
MAX_TEXT_BYTES = 1 * 1024 * 1024
MAX_IMAGE_PIXELS = 40_000_000
REASONS = ("empty_file", "too_large", "unsupported_type", "corrupt_file", "encrypted_pdf", "too_many_pages")


@dataclass(frozen=True)
class Checked:
    ok: bool
    modality: str | None = None      # "text" | "image" | "pdf"
    mime: str | None = None
    pages: int | None = None
    reason: str | None = None        # one of REASONS when not ok
    detail: str = ""


def _no(reason, detail=""): return Checked(False, reason=reason, detail=detail)


def check_bytes(data: bytes) -> Checked:
    if len(data) == 0: return _no("empty_file")
    if len(data) > MAX_BYTES: return _no("too_large", f"{len(data)} bytes > {MAX_BYTES}")
    if data.startswith(b"\x89PNG\r\n\x1a\n") or data.startswith(b"\xff\xd8\xff"):
        mime = "image/png" if data.startswith(b"\x89PNG") else "image/jpeg"
        p = formats.image_problem(data, MAX_IMAGE_PIXELS)            # shared with intake: same checks, same reasons and details
        if p: return _no(*p)
        return Checked(True, "image", mime)
    if data.startswith(b"%PDF-"):
        _, pages, p = formats.open_pdf(data, MAX_PDF_PAGES)
        if p: return _no(*p)
        return Checked(True, "pdf", "application/pdf", pages=pages)
    if len(data) <= MAX_TEXT_BYTES and b"\x00" not in data:
        try: txt = data.decode("utf-8")
        except UnicodeDecodeError: txt = None
        if txt is not None and not any((o < 32 and ch not in "\t\n\r\f") or o == 127 for ch in txt for o in (ord(ch),)):    # control bytes mean binary (GIF, ZIP, ELF headers are valid UTF-8)
            return Checked(True, "text", "text/plain")
    if len(data) > MAX_TEXT_BYTES and b"\x00" not in data[:4096]:
        return _no("too_large", f"text-like file of {len(data)} bytes > {MAX_TEXT_BYTES}")
    return _no("unsupported_type", f"signature {data[:4]!r}")


def check_file(path) -> Checked:
    p = pathlib.Path(path)
    size = p.stat().st_size
    if size > MAX_BYTES: return _no("too_large", f"{size} bytes > {MAX_BYTES}")      # refuse before reading the whole file into memory
    return check_bytes(p.read_bytes())
