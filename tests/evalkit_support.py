"""Shared builders for the evalkit tests: tiny manifests backed by real files in tmp_path, and scripted fake providers."""
import io, json, pathlib, sys, zipfile
ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
from evalkit import inputs, manifest
import providers
from PIL import Image, ImageDraw
from reportlab.lib import pdfencrypt
from reportlab.pdfgen import canvas

CLIENT, PERIOD = "Test Client (SYNTHETIC)", ["2025-04-06", "2026-04-05"]


def lab(doc_type="sales_invoice", date="2025-06-01", total=100.0, cp="Acme (SYN)", to=CLIENT, issue="none", vat=False):
    return dict(doc_type=doc_type, date=date, total=total, counterparty=cp, addressed_to=to, issue=issue, vat_number_present=vat)


def reply(l, conf=0.9, **over):
    """The JSON a perfect model would return for labels `l`, with overrides."""
    r = {k: l[k] for k in ("doc_type", "date", "total", "counterparty", "addressed_to")} | {"vat_number_present": False,
         "confidence": {k: (conf if l[k] is not None else 0.0) for k in ("doc_type", "date", "total", "counterparty")}}
    r.update(over); return r


def png(text="INV", w=160, h=60):
    im = Image.new("RGB", (w, h), "white"); ImageDraw.Draw(im).text((5, 5), text, fill="black"); b = io.BytesIO(); im.save(b, "PNG"); return b.getvalue()


def jpeg(text="INV"):
    im = Image.new("RGB", (160, 60), "white"); ImageDraw.Draw(im).text((5, 5), text, fill="black"); b = io.BytesIO(); im.save(b, "JPEG"); return b.getvalue()


def pdf(pages=1, encrypt=None, tag="x"):
    b = io.BytesIO(); c = canvas.Canvas(b, invariant=1, encrypt=encrypt)
    for n in range(pages): c.drawString(60, 700, f"page {n + 1} {tag}"); c.showPage()
    c.save(); return b.getvalue()


def zipfile_bytes():
    b = io.BytesIO()
    with zipfile.ZipFile(b, "w") as z: z.writestr("a.txt", "x")
    return b.getvalue()


def entry(root, rel, data, category, labels=None, reason=None, did=None):
    p = pathlib.Path(root) / rel; p.parent.mkdir(parents=True, exist_ok=True); p.write_bytes(data)
    c = inputs.check_bytes(data)
    d = dict(id=did or rel.split(".")[0], path=rel, sha256=manifest.sha256_bytes(data), bytes=len(data), category=category, format=rel.rsplit(".", 1)[1], flags={}, review=dict(status="generator_by_construction"))
    if labels is None: d.update(expected_outcome="unsupported", unsupported_reason=reason, modality=None, mime=None, pages=None)
    else: d.update(expected_outcome="extract", modality=c.modality, mime=c.mime, pages=c.pages, labels=labels)
    return d


def mini_manifest(root, split="dev"):
    """3 extractable modalities + junk + text, and 5 unsupported inputs, one per refusal reason."""
    t1 = f"*** SYNTHETIC ***\nSALES INVOICE\nDate: 2025-06-01\nCustomer: Acme (SYN)\nBilled to: {CLIENT}\nTotal GBP: 100.00\n"
    junk = lab("other", None, None, None, None, "not_a_business_doc")
    docs = [entry(root, "t_text.txt", t1.encode(), "clean", lab(), did="t-text"),
            entry(root, "t_junk.txt", b"*** SYNTHETIC ***\nPizza menu\n", "junk", junk, did="t-junk"),
            entry(root, "t_png.png", png(), "photo_png", lab(date="2025-07-01", total=250.0), did="t-png"),
            entry(root, "t_jpg.jpg", jpeg(), "photo_jpeg", lab(date="2025-08-01", total=300.0), did="t-jpg"),
            entry(root, "t_pdf.pdf", pdf(2), "pdf_multipage", lab(date="2025-09-01", total=400.0), did="t-pdf"),
            entry(root, "u_empty.pdf", b"", "unsupported", reason="empty_file", did="u-empty"),
            entry(root, "u_trunc.png", png()[:60], "unsupported", reason="corrupt_file", did="u-trunc"),
            entry(root, "u_zip.pdf", zipfile_bytes(), "unsupported", reason="unsupported_type", did="u-zip"),
            entry(root, "u_enc.pdf", pdf(1, pdfencrypt.StandardEncryption("u", ownerPassword="o")), "unsupported", reason="encrypted_pdf", did="u-enc"),
            entry(root, "u_21.pdf", pdf(21), "unsupported", reason="too_many_pages", did="u-21")]
    m = dict(manifest_version=1, name=f"mini_{split}", split=split, synthetic=True, client=CLIENT, period=PERIOD, docs=docs, label_provenance="test", content_sha256="")
    m["content_sha256"] = manifest.content_sha256(docs); return m


class Scripted(providers.Provider):
    """Fake provider. `fn(text, image, mime) -> str` decides the reply; records exactly what it was handed."""
    supports_images = supports_pdf = True
    def __init__(self, fn, name="scripted"): self.fn, self.name, self.calls = fn, name, []
    def extract(self, system, text, image=None, mime=None):
        self.calls.append((text, image, mime)); return self.fn(text, image, mime)
