"""The product's symbol, "Completion D" (src/brand.py, docs/brand/LOGO.md). Part of: make test-public.

Proves: src/brand.py holds exactly the founder's measured numbers, and docs/brand/LOGO.md still records them as given; the header on every
public page, the demo screen's rail and the favicon all draw those exact shapes in #24466B (the favicon on a #F6F4EF tile, rx 12, the symbol
centred at 62% of the tile's height under one uniform scale); the symbol is decorative (aria-hidden, never focusable) and the product's name
stays the text; no "DD" text mark remains anywhere the site serves, nor in the landing page's hero picture of the demo (a screenshot, so it is
checked by its pixels); and the 16 and 32 px PNG favicons are the same shapes, redrawn here and compared. The display name is product.NAME and is never typed here."""
import html, pathlib, re
from fastapi.testclient import TestClient
import brand, product
from public import app as P, pages
from public.settings import from_env
import sys
ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import build_favicons                                                        # noqa: E402

# the founder's numbers, as given on 16 Oct 2026 (the PNG master's pixels)
COLOUR, TILE = "#24466B", "#F6F4EF"
PATH_A = "M277 256 H555 V363 H384 V661 H512 C580 661 639 606 639 536 V469 H746 V546 C746 668 646 768 512 768 H277 Z"
RECT_B = (618, 746, 256, 384)                    # x 618..746, y 256..384
BOUNDS = (277, 746, 256, 768)                    # x 277..746, y 256..768
SYMBOL = (f'<path fill="{COLOUR}" d="{PATH_A}"/><rect fill="{COLOUR}" x="618" y="256" width="128" height="128"/>')
PUBLIC = ("/", "/trust", "/pilot", "/pilot/thanks", "/privacy", "/terms", "/cookies", "/refunds", "/accessibility", "/no-such-page")


def site():
    return TestClient(P.create_public_app(from_env({"MDA_PUBLIC_DEMO": "1", "DOCSDUE_PILOT_FORM": "off", "DOCSDUE_FORM_SECRET": "b" * 40})),
                      raise_server_exceptions=False)


def text(fragment: str) -> str: return re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", " ", fragment))).strip()


def test_brand_py_holds_exactly_the_measured_numbers_and_the_doc_still_records_them():
    assert (brand.COLOUR, brand.TILE, brand.D_BODY) == (COLOUR, TILE, PATH_A)
    x, y, w, h = brand.SQUARE
    assert (x, x + w, y, y + h) == RECT_B
    x0, y0, w0, h0 = brand.VIEWBOX
    assert (x0, x0 + w0, y0, y0 + h0) == BOUNDS
    pts = build_favicons.outline()
    xs, ys = [p[0] for p in pts], [p[1] for p in pts]
    assert (min(xs), max(xs), min(ys), max(ys)) == BOUNDS, "path A spans exactly the symbol's bounds"
    doc = (ROOT / "docs/brand/LOGO.md").read_text()
    for line in ("Colour: #24466B on a #F6F4EF background (background only for the favicon tile).", "Symbol bounds x 277..746, y 256..768.",
                 f"Path A (the D body): {PATH_A}", "Rect B (the completing square, separate): x 618..746, y 256..384."):
        assert line in doc, line


def test_the_symbol_is_the_exact_shapes_in_one_colour_and_decorative():
    svg = brand.symbol_svg("brand-mark")
    assert svg == (f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="277 256 469 512" class="brand-mark" aria-hidden="true" focusable="false">'
                   f"{SYMBOL}</svg>")
    assert "currentColor" not in svg and "<text" not in svg and "<script" not in svg and "href" not in svg


def test_the_favicon_is_the_symbol_on_its_tile_centred_at_62_percent_under_one_uniform_scale():
    r = site().get("/favicon.svg")
    assert r.status_code == 200 and r.headers["content-type"].startswith("image/svg+xml")
    svg = r.text
    assert svg.startswith('<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 64 64" width="64" height="64">')
    assert f'<rect width="64" height="64" rx="12" fill="{TILE}"/>' in svg and SYMBOL in svg and "<text" not in svg
    a, b, c, d, tx, ty = (float(v) for v in re.search(r'<g transform="matrix\(([^)]+)\)">', svg).group(1).split())
    assert a == d and b == c == 0, "one uniform scale, no rotation or skew: the measured shapes, not a redrawing"
    left, right, top, bottom = (a * BOUNDS[0] + tx, a * BOUNDS[1] + tx, a * BOUNDS[2] + ty, a * BOUNDS[3] + ty)
    assert abs((bottom - top) / 64 - 0.62) < 0.001, "62% of the tile's height"
    assert abs((left + right) / 2 - 32) < 0.01 and abs((top + bottom) / 2 - 32) < 0.01, "centred"


def test_every_page_has_the_symbol_then_the_name_and_the_demo_tag_and_the_three_icons():
    c = site()
    for path in PUBLIC:
        page = c.get(path).text
        head = page[page.index('<a class="brand"'):page.index("</a>", page.index('<a class="brand"')) + 4]
        assert head == (f'<a class="brand" href="/">{brand.symbol_svg("brand-mark")}<span class="brand-name">{html.escape(product.NAME)}</span> '
                        '<span class="brand-tag">Demo</span></a>'), path
        assert text(head) == f"{product.NAME} Demo", "the link's text, and so its accessible name, is unchanged"
        assert pages.ICON_LINKS in page, path
    demo = c.get("/demo").text
    assert pages.ICON_LINKS in demo
    assert f'<p class="mark">{brand.symbol_svg("mark-symbol")}<span class="visually-hidden">{html.escape(product.NAME)}</span></p>' in demo


def test_no_dd_text_mark_remains_anywhere_the_site_serves():
    c = site()
    served = {p: c.get(p).text for p in (*PUBLIC, "/demo", "/favicon.svg")}
    for path, page in served.items():
        assert not re.search(r">\s*DD\s*<", page), f"{path}: a DD text mark"
        assert not re.search(r'class="mark"[^>]*aria-label', page), f"{path}: the old labelled paragraph"
    assert "<text" not in served["/favicon.svg"]
    for rel in ("src/api/static/review/index.html", "src/api/static/staff/index.html"):
        assert "{{monogram}}" not in (ROOT / rel).read_text() and not re.search(r">\s*DD\s*<", (ROOT / rel).read_text()), rel
    assert not hasattr(product, "mark")


def test_the_small_favicons_are_the_same_shapes_redrawn_and_served_as_png():
    from PIL import Image, ImageChops
    c = site()
    for size in (16, 32):
        path = ROOT / f"src/public/static/brand/favicon-{size}.png"
        got = Image.open(path).convert("RGBA")
        assert got.size == (size, size)
        want = build_favicons.draw(size)
        assert max(ImageChops.difference(got, want).getextrema()[i][1] for i in range(4)) <= 2, f"favicon-{size}.png is the drawing of src/brand.py"
        r = c.get(f"/static/brand/favicon-{size}.png")
        assert r.status_code == 200 and r.headers["content-type"] == "image/png" and r.content == path.read_bytes()
        ink = [px for px in got.getdata() if px[3] == 255 and sum(abs(px[i] - int(COLOUR[1 + 2 * i:3 + 2 * i], 16)) for i in range(3)) < 6]
        assert len(ink) >= size * size // 8, "the symbol is drawn in #24466B"


def rail_symbol(path: pathlib.Path) -> tuple[int, tuple[int, int, int, int] | None]:
    """The #24466B pixels in the top of the rail of a 2x queue screenshot (scripts/capture_product_shots.py): how many, and their bounds."""
    from PIL import Image
    im = Image.open(path).convert("RGB").crop((0, 0, 300, 140))                 # the rail's top, where its mark sits (CSS px x 0..150, y 0..70)
    ink = [(i % im.width, i // im.width) for i, px in enumerate(im.get_flattened_data())
           if sum(abs(a - b) for a, b in zip(px, (0x24, 0x46, 0x6B))) < 24]   # WebP is lossy: near the colour, not exactly it
    if not ink: return 0, None
    xs, ys = [x for x, _ in ink], [y for _, y in ink]
    return len(ink), (min(xs), min(ys), max(xs) + 1, max(ys) + 1)


def test_the_landing_pages_hero_picture_shows_the_symbol_in_the_rail_not_dd():
    """The pictures predate the symbol unless recaptured (make product-shots): the old "DD" was ink, with no #24466B pixel at all."""
    count, box = rail_symbol(ROOT / "src/public/static/shots/queue.webp")
    assert count >= 600 and box, (count, box)
    w, h = box[2] - box[0], box[3] - box[1]
    assert 44 <= h <= 54 and abs(w / h - 469 / 512) < 0.05, f"the symbol at the rail's size (1.75rem, at 2x) and proportions: {box}"
    home = site().get("/").text
    assert home.count('<img src="/static/shots/queue.webp"') == 1 and 'fetchpriority="high"' in home, "and it is the landing page's hero picture"
