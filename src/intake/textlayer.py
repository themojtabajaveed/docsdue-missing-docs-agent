"""The text a document carries, read ONLY inside the sandbox (sandbox.text_layer) from the RELEASED bytes. This is what extraction sends to a model
and what every reported quote is checked against, so it must be the document's own text, never a model's.
  PDF   the text layer of each page through PDFium (pypdfium2): at most 20 pages, 20,000 characters a page. A page without text (a scan) gives ''.
  CSV   the released (already neutralised) file as one page of text, at most 100,000 characters.
  PNG/JPEG  no text layer (no OCR in M4): no pages.
Text is normalised to NFC with control characters other than tab and newline removed."""
import re, unicodedata
from .formats import Verdict, sniff

MAX_PAGES, PAGE_CHARS, CSV_CHARS = 20, 20_000, 100_000
CTRL = re.compile(r"[\x00-\x08\x0b-\x1f\x7f-\x9f\u200b-\u200f\u202a-\u202e\u2060-\u2064\ufeff]")


def _clean(s: str, cap: int) -> str:
    s = unicodedata.normalize("NFC", s.replace("\r\n", "\n").replace("\r", "\n"))
    return CTRL.sub("", s)[:cap]


def _pdf(data: bytes) -> list[str]:
    import pypdfium2 as pdfium
    doc = pdfium.PdfDocument(data)
    try:
        out = []
        for i in range(min(len(doc), MAX_PAGES)):
            page = doc[i]
            try:
                tp = page.get_textpage()
                try: out.append(_clean(tp.get_text_range(), PAGE_CHARS))
                finally: tp.close()
            finally: page.close()
        return out
    finally: doc.close()


def extract(data: bytes) -> dict:
    """Sandbox target. {'verdict', 'released': None, 'pages': [{'kind': 'text', 'width': None, 'height': None, 'data': utf-8 bytes}, ...]}.
    An image gives verdict ok with NO pages key value of text (an empty list is not allowed by the protocol), signalled by kind 'none'."""
    kind = sniff(data) or "csv"
    try:
        if kind == "pdf": texts = _pdf(data)
        elif kind == "csv": texts = [_clean(data.decode("utf-8-sig"), CSV_CHARS)]
        elif kind in ("png", "jpeg"): texts = None
        else: return {"verdict": Verdict(False, reason="text_failed", detail=f"no text layer reader for {kind}").to_dict(), "released": None}
    except MemoryError: raise
    except Exception as e:
        return {"verdict": Verdict(False, reason="text_failed", detail=f"{type(e).__name__}: {str(e)[:100]}").to_dict(), "released": None}
    if texts is None:
        return {"verdict": Verdict(True, kind=kind).to_dict(), "released": None, "pages": [{"kind": "none", "width": None, "height": None, "data": b""}]}
    pages = [{"kind": "text", "width": None, "height": None, "data": t.encode("utf-8")} for t in texts] or [{"kind": "none", "width": None, "height": None, "data": b""}]
    return {"verdict": Verdict(True, kind=kind, pages=len(texts)).to_dict(), "released": None, "pages": pages}
