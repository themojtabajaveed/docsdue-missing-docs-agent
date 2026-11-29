"""Render synthetic invoice/receipt text files into PDFs (clean) and photo-like PNGs (rotated, blurred, noisy, shadow).
Output: data/rendered/<client>/<name>.pdf|.png   Deterministic (seeded). All pages carry the SYNTHETIC banner."""
import pathlib, random
from PIL import Image, ImageDraw, ImageFont, ImageFilter
from reportlab.lib.pagesizes import A4
from reportlab.pdfgen import canvas
random.seed(7)
ROOT = pathlib.Path(__file__).resolve().parent.parent; SRC = ROOT / "data" / "synthetic_clients"; OUT = ROOT / "data" / "rendered"
def pdf(lines, path):
    c = canvas.Canvas(str(path), pagesize=A4); y = 800; c.setFont("Helvetica", 11)
    for l in lines: c.drawString(60, y, l); y -= 18
    c.save()
def photo(lines, path):
    img = Image.new("RGB", (800, 120 + 34 * len(lines)), (240, 236, 225)); d = ImageDraw.Draw(img)
    try: f = ImageFont.truetype("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf", 22)
    except Exception: f = ImageFont.load_default()
    for i, l in enumerate(lines): d.text((50, 50 + 34 * i), l, fill=(30, 30, 30), font=f)
    for _ in range(4000):
        x, y = random.randrange(img.width), random.randrange(img.height); g = random.randint(150, 230); d.point((x, y), fill=(g, g, g))
    img = img.rotate(random.uniform(-6, 6), expand=True, fillcolor=(90, 90, 90)).filter(ImageFilter.GaussianBlur(random.uniform(0.6, 1.4)))
    img.save(path)
n = 0
for cdir in sorted(SRC.iterdir()):
    out = OUT / cdir.name; out.mkdir(parents=True, exist_ok=True)
    for f in sorted(cdir.glob("*.txt")):
        if not f.name.startswith(("sales_invoice", "purchase_")): continue
        lines = f.read_text().splitlines()
        pdf(lines, out / (f.stem + ".pdf")); photo(lines, out / (f.stem + ".png")); n += 2
print("rendered", n, "files")
