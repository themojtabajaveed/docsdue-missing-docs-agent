"""Generate the labelled EVAL SET (SYNTHETIC). 54 documents, harder than the clean pack.
Client under test: 'Evalset Client (SYNTHETIC)', accounting period 2025-04-06 .. 2026-04-05.
Each doc has ground-truth labels incl. an `issue` the system should catch:
  none | wrong_year (date outside the period) | wrong_client (addressed to someone else) | not_a_business_doc
Formats: clean, british_text_date, numeric_date, ocr_noise (handwritten/photo-like errors), plus PNG renders of some."""
import json, random, pathlib, datetime as dt
from PIL import Image, ImageDraw, ImageFont, ImageFilter
random.seed(2026)
ROOT = pathlib.Path(__file__).resolve().parent.parent; OUT = ROOT / "data" / "evalset"; OUT.mkdir(parents=True, exist_ok=True)
CLIENT = "Evalset Client (SYNTHETIC)"; OTHER = "Someone Else Ltd (SYNTHETIC)"
SUP = ["Screwfix Direct (SYN)", "Staples Office (SYN)", "Adobe Subscription (SYN)", "Shell Fuel (SYN)", "Toolstation (SYN)", "BT Business (SYN)"]
CUS = ["Meridian Estates (SYN)", "Calder & Webb (SYN)", "Northgate Dental (SYN)", "Foxley Homes (SYN)"]
MARK = "*** SYNTHETIC DOCUMENT - FICTIONAL ***"
def ordinal(n): return f"{n}{'th' if 11 <= n % 100 <= 13 else {1:'st',2:'nd',3:'rd'}.get(n % 10,'th')}"
def noise(t):
    for a, b in (("l", "1"), ("O", "0"), ("S", "5")):
        if random.random() < 0.5: t = t.replace(a, b, 1)
    return t
def fmt_doc(kind, fmt, date, total, cp, to):
    tl = {"sales_invoice": "SALES INVOICE", "purchase_invoice": "PURCHASE INVOICE", "purchase_receipt": "PURCHASE RECEIPT"}[kind]
    who = "Customer" if kind == "sales_invoice" else "Supplier"
    d = {"clean": date.isoformat(), "british_text_date": f"{ordinal(date.day)} {date.strftime('%B %Y')}", "numeric_date": date.strftime("%d/%m/%y"), "ocr_noise": date.isoformat()}[fmt]
    amt = {"clean": f"{total}", "british_text_date": f"£{total:,.2f}", "numeric_date": f"{total} GBP", "ocr_noise": f"{total}"}[fmt]
    lines = [MARK, tl, f"Date: {d}", f"{who}: {cp}", f"Billed to: {to}", f"Total GBP: {amt}"] if fmt != "british_text_date" else [MARK, tl, f"Date: {d}", f"{who}: {cp}", f"Billed to: {to}", f"Amount due: {amt}"]
    if fmt == "ocr_noise": lines = [noise(l) if i in (1, 3) else l for i, l in enumerate(lines)] ; lines[5] = "Tota1 GBP: " + amt   # label damaged, value intact
    return "\n".join(lines) + "\n"
def render(text, path):
    f = ImageFont.truetype("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf", 22); lines = text.splitlines()
    img = Image.new("RGB", (820, 110 + 36 * len(lines)), (238, 232, 218)); d = ImageDraw.Draw(img)
    for i, l in enumerate(lines): d.text((40 + random.randint(-6, 6), 40 + 36 * i + random.randint(-3, 3)), l, fill=(25, 25, 60), font=f)   # wobbly baseline
    img = img.rotate(random.uniform(-9, 9), expand=True, fillcolor=(70, 70, 70)).filter(ImageFilter.GaussianBlur(random.uniform(0.8, 1.6))); img.save(path)
labels = []; n = 0
def add(kind, fmt, year_shift=0, to=CLIENT, issue="none", png=False):
    global n; n += 1
    date = dt.date(2025, 4, 10) + dt.timedelta(days=random.randint(0, 340)); date = date.replace(year=date.year + year_shift) if year_shift else date
    total = round(random.uniform(40, 3200), 2); cp = random.choice(CUS if kind == "sales_invoice" else SUP)
    name = f"doc{n:02d}_{kind}_{fmt}" + ("_img" if png else ""); text = fmt_doc(kind, fmt, date, total, cp, to)
    if png: render(text, OUT / f"{name}.png")
    else: (OUT / f"{name}.txt").write_text(text)
    labels.append(dict(file=name + (".png" if png else ".txt"), doc_type=kind, date=date.isoformat(), total=total, counterparty=cp, addressed_to=to, issue=issue, category=fmt + ("_img" if png else "")))
kinds = ["sales_invoice", "purchase_invoice", "purchase_receipt"]
for i in range(8): add(kinds[i % 3], "clean")
for i in range(7): add(kinds[i % 3], "british_text_date")
for i in range(7): add(kinds[i % 3], "numeric_date")
for i in range(7): add(kinds[i % 3], "ocr_noise")
for i in range(8): add(kinds[i % 3], random.choice(["clean", "ocr_noise"]), png=True)
for i in range(6): add(kinds[i % 3], "clean", year_shift=-1 if i % 2 else -2, issue="wrong_year")
for i in range(6): add(kinds[i % 3], "clean", to=OTHER, issue="wrong_client")
junk = ["Takeaway menu - Mango Tree Thai (SYN)\nPad thai 9.50\nGreen curry 10.50", "Hi, are we still on for Thursday? Thanks, Sam (SYNTHETIC MESSAGE)",
        "Holiday booking confirmation - Costa del Sol (SYN)\nPersonal, not business", "Gym membership reminder (SYN) - personal"]
for j in junk:
    n += 1; name = f"doc{n:02d}_other_junk"; (OUT / f"{name}.txt").write_text(MARK + "\n" + j + "\n")
    labels.append(dict(file=name + ".txt", doc_type="other", date=None, total=None, counterparty=None, addressed_to=None, issue="not_a_business_doc", category="junk"))
(OUT / "labels.json").write_text(json.dumps(dict(synthetic=True, client=CLIENT, period=["2025-04-06", "2026-04-05"], docs=labels), indent=2))
print(len(labels), "labelled docs"); 
import collections; print(dict(collections.Counter(l["category"] for l in labels)), dict(collections.Counter(l["issue"] for l in labels)))
