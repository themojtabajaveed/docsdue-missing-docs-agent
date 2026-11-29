"""What a client may upload, decided by CONTENT (signature and structure), never by file name or declared Content-Type.

Supported (founder decision, M3): PDF, PNG, JPEG and safe CSV. Everything else is refused with a reason a person can act on.
Beyond the type itself the checks refuse what the brief names as unsafe: archives, Office/OLE files (macros), executables and scripts, encrypted PDFs,
PDFs with active content (JavaScript, launch/submit/import actions, embedded files, XFA, rich media), polyglots (a second format hidden inside or after
the first), and inputs over the size, page or pixel limits. Nothing is ever executed, rendered or followed.

`inspect()` parses untrusted bytes, so production code runs it only inside the sandbox (src/intake/sandbox.py), never in the API process.
The image and PDF primitives are shared with the evaluation pre-flight (src/evalkit/inputs.py), whose refusal reasons and details they reproduce exactly."""
import csv, dataclasses, io, logging, re
from .csvsafe import safe_intake_cell

logging.getLogger("pypdf").setLevel(logging.CRITICAL)      # parse warnings on hostile files are noise; the refusal reason is returned instead

MAX_BYTES = 20 * 1024 * 1024          # proposed pilot limits (brief section 6): 20 MB per file, 20 PDF pages
MAX_PDF_PAGES = 20
MAX_IMAGE_PIXELS = 40_000_000
MAX_CSV_BYTES = 5 * 1024 * 1024
MAX_CSV_ROWS = 100_000
MAX_CSV_COLUMNS = 200
MAX_CSV_FIELD = 32_768
MAX_PDF_OBJECTS = 200_000

# reason -> what the person who sent the file can do about it (shown verbatim by the API; no file content is ever echoed)
REASONS = {
    "empty_file": "The file is empty. Please send the document again.",
    "too_large": "The file is over the size limit (20 MB per file; images up to 40 megapixels). Please send a smaller copy or split it.",
    "too_many_pages": "The PDF has more than 20 pages. Please split it into smaller PDFs.",
    "unsupported_type": "This file type is not accepted. Please send a PDF, a PNG or JPEG photo, or a CSV file.",
    "archive_refused": "Archives (ZIP, RAR, 7z, gzip and similar) are not accepted. Please send the documents inside it individually.",
    "office_refused": "Word, Excel and other Office files are not accepted (they can carry macros). Please save the document as PDF, or the spreadsheet as CSV.",
    "executable_refused": "Programs and scripts are not accepted.",
    "corrupt_file": "The file appears damaged or incomplete and could not be read. Please send it again, or re-save it and resend.",
    "encrypted_pdf": "The PDF is password-protected. Please send a copy without a password.",
    "active_content": "The PDF contains active content (scripts, embedded files, forms that submit data or actions that launch programs). Please print it to a new PDF and send that.",
    "polyglot": "The file contains data of a second kind hidden inside or after it. Please re-save the document and send it again.",
    "csv_invalid": "The CSV could not be read as a UTF-8, comma-separated table (or it exceeds 5 MB, 100,000 rows or 200 columns). Please export it again as CSV (UTF-8).",
    "too_complex": "The file could not be checked safely within the processing limits. Please send a simpler or smaller copy.",
    "malware_detected": "The file was flagged by the malware scanner and has been blocked. Please contact the practice.",
}
_SIG = [  # (prefix, offset, kind)
    (b"\x89PNG\r\n\x1a\n", 0, "png"), (b"\xff\xd8\xff", 0, "jpeg"), (b"%PDF-", 0, "pdf"),
    (b"PK\x03\x04", 0, "zip"), (b"PK\x05\x06", 0, "zip"), (b"PK\x07\x08", 0, "zip"), (b"Rar!\x1a\x07", 0, "archive"), (b"7z\xbc\xaf\x27\x1c", 0, "archive"),
    (b"\x1f\x8b", 0, "archive"), (b"BZh", 0, "archive"), (b"\xfd7zXZ\x00", 0, "archive"), (b"\x28\xb5\x2f\xfd", 0, "archive"), (b"ustar", 257, "archive"),
    (b"MSCF", 0, "archive"), (b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1", 0, "office"), (b"{\\rtf", 0, "office"),
    (b"\x7fELF", 0, "executable"), (b"MZ", 0, "executable"), (b"\xcf\xfa\xed\xfe", 0, "executable"), (b"\xfe\xed\xfa\xcf", 0, "executable"),
    (b"\xca\xfe\xba\xbe", 0, "executable"), (b"#!", 0, "executable"), (b"\x00asm", 0, "executable"),
    (b"GIF8", 0, "other"), (b"BM", 0, "other"), (b"II*\x00", 0, "other"), (b"MM\x00*", 0, "other"), (b"RIFF", 0, "other"), (b"\x00\x00\x00\x0cjP", 0, "other"),
]
_FTYP = re.compile(rb"^....ftyp(heic|heix|mif1|msf1|avif|isom|mp4|qt  |M4A )", re.S)      # HEIC/AVIF photos and video containers
_REFUSE_KIND = {"zip": "archive_refused", "archive": "archive_refused", "office": "office_refused", "executable": "executable_refused", "other": "unsupported_type"}
# a second format inside the first: zip needs BOTH a local header and an end-of-central-directory record, so a stray 4-byte match cannot trigger it
_FOREIGN = [(b"\x7fELF", "ELF executable"), (b"<script", "HTML script"), (b"<?php", "PHP script"), (b"<html", "HTML document")]
_PDF_DANGER_NAMES = {"JavaScript", "JS", "Launch", "EmbeddedFile", "EmbeddedFiles", "RichMedia", "XFA", "SubmitForm", "ImportData", "GoToE", "RichMediaExecute"}
_PDF_DANGER_ACTIONS = {"/JavaScript", "/Launch", "/SubmitForm", "/ImportData", "/GoToE", "/RichMediaExecute", "/Rendition", "/Movie", "/Sound"}
_PDF_DANGER_KEYS = {"/JS", "/JavaScript", "/EmbeddedFile", "/EmbeddedFiles", "/RichMedia", "/XFA", "/Launch"}
_NAME = re.compile(rb"/([A-Za-z0-9#]{2,40})")


@dataclasses.dataclass(frozen=True)
class Verdict:
    ok: bool
    kind: str | None = None           # "pdf" | "png" | "jpeg" | "csv"
    mime: str | None = None
    pages: int | None = None
    reason: str | None = None         # a key of REASONS when not ok
    detail: str = ""                  # for staff and logs: never contains document text
    formula_cells: int = 0            # CSV: cells that will be neutralised on release

    def to_dict(self): return dataclasses.asdict(self)


def _no(reason, detail=""): return Verdict(False, reason=reason, detail=detail)


_SHORT = {b"MZ", b"BM", b"BZh"}        # short signatures that could also begin a CSV cell ("MZ Ltd,...", "BMW,..."): they count only on binary-looking data


def sniff(data: bytes) -> str | None:
    for sig, off, kind in _SIG:
        if data[off:off + len(sig)] != sig: continue
        if sig in _SHORT and not (b"\x00" in data[:64] or (sig == b"BZh" and data[3:4].isdigit())): continue
        return kind
    if _FTYP.match(data[:16]): return "other"
    return None


# ------------------------------------------------------------------------------------------------ primitives shared with the evaluation pre-flight
def image_problem(data: bytes, max_pixels: int = MAX_IMAGE_PIXELS):
    """(reason, detail) if a PNG/JPEG cannot be accepted, else None. Pixel count is checked from the header BEFORE decoding; then a full decode."""
    from PIL import Image
    try:
        img = Image.open(io.BytesIO(data))
        if img.width * img.height > max_pixels: return "too_large", f"{img.width}x{img.height} pixels"
        img.load()                                    # full decode: a truncated file raises here
    except Exception as e:                            # PIL raises many types (OSError, SyntaxError, DecompressionBombError...)
        return "corrupt_file", f"{type(e).__name__}: {str(e)[:120]}"
    return None


def open_pdf(data: bytes, max_pages: int = MAX_PDF_PAGES):
    """(reader, pages, None) or (None, None, (reason, detail)). Any encryption is refused, even one that opens with an empty password."""
    from pypdf import PdfReader
    try:
        reader = PdfReader(io.BytesIO(data), strict=False)
        if reader.is_encrypted: return None, None, ("encrypted_pdf", "")
        pages = len(reader.pages)
    except Exception as e:
        return None, None, ("corrupt_file", f"{type(e).__name__}: {str(e)[:120]}")
    if pages == 0: return None, None, ("corrupt_file", "no pages")
    if pages > max_pages: return None, pages, ("too_many_pages", f"{pages} pages > {max_pages}")
    return reader, pages, None


# ------------------------------------------------------------------------------------------------ intake-only checks
def _decode_name(raw: bytes) -> str:
    return re.sub(rb"#([0-9A-Fa-f]{2})", lambda m: bytes([int(m[1], 16)]), raw).decode("latin-1")


def pdf_active_content(data: bytes, reader) -> str | None:
    """Two independent looks: every name token in the raw bytes (with #xx escapes decoded, so /J#61vaScript is /JavaScript), and every object
    pypdf can resolve, including objects packed inside compressed object streams that a raw scan cannot see."""
    for m in _NAME.finditer(data):
        n = _decode_name(m[1])
        if n in _PDF_DANGER_NAMES: return f"name /{n}"
    ids = {(i, g) for g, d in reader.xref.items() for i in d} | {(i, 0) for i in getattr(reader, "xref_objStm", {})}
    if len(ids) > MAX_PDF_OBJECTS: return f"{len(ids)} objects"
    from pypdf.generic import DictionaryObject, IndirectObject
    for i, g in ids:
        try: o = reader.get_object(IndirectObject(i, g, reader))
        except Exception: continue
        if not isinstance(o, DictionaryObject): continue
        hit = _PDF_DANGER_KEYS.intersection(o.keys())
        if hit: return f"key {sorted(hit)[0]}"
        if str(o.get("/S", "")) in _PDF_DANGER_ACTIONS: return f"action {o.get('/S')}"
        if str(o.get("/Type", "")) == "/EmbeddedFile" or ("/EF" in o and str(o.get("/Type", "")) == "/Filespec"): return "embedded file"
    return None


def _zip_inside(data: bytes) -> bool: return b"PK\x03\x04" in data and b"PK\x05\x06" in data


def _png_end(data: bytes) -> int | None:
    """Offset just past the IEND chunk, walking the chunk structure; None if the structure is broken."""
    i = 8
    while i + 12 <= len(data):
        n = int.from_bytes(data[i:i + 4], "big")
        if n > len(data): return None
        typ, i = data[i + 4:i + 8], i + 12 + n
        if typ == b"IEND": return i
    return None


def polyglot(kind: str, data: bytes) -> str | None:
    if _zip_inside(data): return "ZIP archive inside"
    if kind == "pdf":
        end = data.rfind(b"%%EOF")
        if end < 0: return None                                      # pypdf tolerates a missing trailer marker; the structural checks already ran
        tail = data[end + 5:].strip(b"\r\n\t \x00\x0c")
        if tail: return f"{len(tail)} bytes after the end of the PDF"
        if b"\x7fELF" in data: return "ELF executable inside"
        return None
    low = data.lower()
    for sig, what in _FOREIGN + [(b"%pdf-", "PDF document")]:
        if low.find(sig, 1) >= 0: return f"{what} inside"
    if kind == "png":
        end = _png_end(data)
        if end is not None and data[end:]: return f"{len(data) - end} bytes after the end of the image"
    if kind == "jpeg":
        end = data.rfind(b"\xff\xd9")
        tail = data[end + 2:].strip(b"\x00\r\n\t ") if end >= 0 else b""
        if tail: return f"{len(tail)} bytes after the end of the image"
    return None


def _csv(data: bytes) -> Verdict:
    if len(data) > MAX_CSV_BYTES: return _no("csv_invalid", f"{len(data)} bytes > {MAX_CSV_BYTES}")
    try: text = data.decode("utf-8-sig")
    except UnicodeDecodeError as e: return _no("unsupported_type", f"not UTF-8 text (byte {e.start})")
    if any((o < 32 and ch not in "\t\n\r") or o == 127 for ch in text for o in (ord(ch),)):
        return _no("unsupported_type", "control characters: not a text table")         # GIF/ZIP/ELF headers can be valid UTF-8; control bytes mean binary
    rows, formulas, width = 0, 0, None
    try:
        csv.field_size_limit(MAX_CSV_FIELD)
        for r in csv.reader(io.StringIO(text, newline=""), strict=True):
            if not r: continue                                         # blank line
            rows += 1
            if width is None:
                if len(r) < 2: return _no("unsupported_type", "one-column text, not a CSV table")
                width = len(r)
            if rows > MAX_CSV_ROWS: return _no("csv_invalid", f"more than {MAX_CSV_ROWS} rows")
            if len(r) > MAX_CSV_COLUMNS: return _no("csv_invalid", f"row {rows} has {len(r)} columns > {MAX_CSV_COLUMNS}")
            if len(r) != width: return _no("csv_invalid", f"row {rows} has {len(r)} columns, the first row has {width}")   # prose with a comma is not a table
            formulas += sum(safe_intake_cell(c) != c for c in r)
    except csv.Error as e: return _no("csv_invalid", f"row {rows + 1}: {str(e)[:80]}")
    if rows == 0: return _no("empty_file", "no rows")
    return Verdict(True, "csv", "text/csv", formula_cells=formulas)


def inspect(data: bytes) -> Verdict:
    if not data: return _no("empty_file")
    if len(data) > MAX_BYTES: return _no("too_large", f"{len(data)} bytes > {MAX_BYTES}")
    kind = sniff(data)
    if kind in _REFUSE_KIND: return _no(_REFUSE_KIND[kind], f"signature {data[:4]!r}")
    if kind in ("png", "jpeg"):
        p = image_problem(data)
        if p and p[1].startswith("DecompressionBombError"): return _no("too_large", p[1][:120])     # Pillow refuses huge headers itself, before our pixel check
        if p: return _no(*p)
        g = polyglot(kind, data)
        if g: return _no("polyglot", g)
        return Verdict(True, kind, "image/png" if kind == "png" else "image/jpeg")
    if kind == "pdf":
        reader, pages, p = open_pdf(data)
        if p: return _no(*p)
        g = polyglot("pdf", data)
        if g: return _no("polyglot", g)
        a = pdf_active_content(data, reader)
        if a: return _no("active_content", a)
        return Verdict(True, "pdf", "application/pdf", pages=pages)
    return _csv(data)


def release(verdict: Verdict, data: bytes) -> bytes:
    """The bytes staff may download once a file is clean. A CSV with formula-like cells is rewritten with each of them neutralised (the original
    stays in quarantine as evidence); every other accepted file, including a CSV without such cells, is released unchanged."""
    if not verdict.ok: raise ValueError("only an accepted file can be released")
    if verdict.kind != "csv" or verdict.formula_cells == 0: return data       # nothing to neutralise: the original bytes, untouched
    buf = io.StringIO(newline="")
    w = csv.writer(buf, quoting=csv.QUOTE_MINIMAL, lineterminator="\r\n")
    csv.field_size_limit(MAX_CSV_FIELD)
    for r in csv.reader(io.StringIO(data.decode("utf-8-sig"), newline=""), strict=True): w.writerow([safe_intake_cell(c) for c in r])
    return buf.getvalue().encode("utf-8")


def process(data: bytes) -> dict:
    """Sandbox entry point: the verdict and, for an accepted file, the bytes to release."""
    v = inspect(data)
    return {"verdict": v.to_dict(), "released": release(v, data) if v.ok else None}
