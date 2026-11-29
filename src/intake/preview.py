"""Evidence previews, rendered ONLY inside the sandbox (sandbox.preview), from the RELEASED bytes of a clean file.

  PDF   each page rasterised with PDFium (pypdfium2): at most 20 pages, the long side at most 1600 px; the form environment is never initialised, so no
        form script or XFA can run, and no link is followed. The original PDF is never sent to a browser.
  PNG/JPEG  decoded and re-encoded by Pillow (EXIF orientation applied, every metadata chunk and anything after the pixels dropped), long side at most 1600 px.
  CSV   the first 50 rows and 50 columns, cells neutralised and cut to 200 characters, as JSON: a client never sees it, staff tools must still escape it on display.
Output is always fresh PNG (or JSON rows) made from pixels or parsed cells: nothing of the original file's structure survives into a preview."""
import csv, io, json
from .csvsafe import safe_intake_cell
from .formats import Verdict, sniff

MAX_SIDE = 1600
MAX_PAGES = 20
CSV_ROWS = 50
CSV_CELL = 200
CSV_COLS = 50


def _png(img) -> dict:
    from PIL import Image
    if img.mode not in ("RGB", "L"):
        bg = Image.new("RGB", img.size, (255, 255, 255))
        bg.paste(img.convert("RGBA"), mask=img.convert("RGBA").split()[-1]); img = bg
    img.thumbnail((MAX_SIDE, MAX_SIDE))
    b = io.BytesIO(); img.save(b, "PNG", optimize=False, compress_level=6)              # no info/exif/icc arguments: nothing is carried over
    return {"kind": "png", "width": img.width, "height": img.height, "data": b.getvalue()}


def _pdf(data: bytes) -> list[dict]:
    import pypdfium2 as pdfium
    doc = pdfium.PdfDocument(data)
    try:
        out = []
        for i in range(min(len(doc), MAX_PAGES)):
            page = doc[i]
            try:
                w, h = page.get_size()
                scale = max(0.01, min(2.0, MAX_SIDE / max(w, h, 1)))
                bitmap = page.render(scale=scale, may_draw_forms=False)
                out.append(_png(bitmap.to_pil()))
            finally: page.close()
        return out
    finally: doc.close()


def _image(data: bytes) -> dict:
    from PIL import Image, ImageOps
    img = Image.open(io.BytesIO(data)); img.load()
    return _png(ImageOps.exif_transpose(img))


def _csv(data: bytes) -> dict:
    rows, wide = [], False
    reader = csv.reader(io.StringIO(data.decode("utf-8-sig"), newline=""), strict=True)
    for r in reader:
        if not r: continue
        if len(rows) == CSV_ROWS: break
        rows.append([safe_intake_cell(c)[:CSV_CELL] for c in r[:CSV_COLS]])
        wide = wide or len(r) > CSV_COLS
    more = wide or any(True for r in reader if r)
    body = json.dumps({"rows": rows, "truncated": more}, ensure_ascii=False).encode()
    return {"kind": "rows", "width": None, "height": None, "data": body}


def render(data: bytes) -> dict:
    """Sandbox target. {'verdict': ..., 'released': None, 'pages': [{kind, width, height, data}]}."""
    kind = sniff(data) or "csv"
    try:
        if kind == "pdf": pages = _pdf(data)
        elif kind in ("png", "jpeg"): pages = [_image(data)]
        elif kind == "csv": pages = [_csv(data)]
        else: return {"verdict": Verdict(False, reason="preview_failed", detail=f"no preview for {kind}").to_dict(), "released": None}
    except MemoryError: raise
    except Exception as e:
        return {"verdict": Verdict(False, reason="preview_failed", detail=f"{type(e).__name__}: {str(e)[:100]}").to_dict(), "released": None}
    if not pages: return {"verdict": Verdict(False, reason="preview_failed", detail="no pages").to_dict(), "released": None}
    return {"verdict": Verdict(True, kind=kind, pages=len(pages)).to_dict(), "released": None, "pages": pages}
