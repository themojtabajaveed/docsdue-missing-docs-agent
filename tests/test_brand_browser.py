"""The symbol in Chromium at 320, 390 and 1280 px (src/brand.py). Part of: make test-public-ui.

Proves: the header link shows the symbol beside the name and the "Demo" tag, keeps its accessible name, colour and focus ring, and does not
overflow at 320 px; the symbol renders in #24466B at the master's proportions; the demo rail shows the symbol where the "DD" text was (on wide
screens; phones hide the rail's mark, as before); nothing is fetched from another host and nothing is stored on the device."""
import pathlib, socket, threading, time
import pytest, uvicorn
import product
from public import app as P
from public.settings import from_env
from test_staff_ui_browser import browser                                    # noqa: F401 (fixture)

SIZES = {320: 720, 390: 844, 1280: 900}
INK = (0x1C, 0x1B, 0x19)                                                     # the link's colour before and after (public.css --ink)


@pytest.fixture(scope="module")
def site():
    app = P.create_public_app(from_env({"MDA_PUBLIC_DEMO": "1", "DOCSDUE_PILOT_FORM": "off", "DOCSDUE_FORM_SECRET": "z" * 40}))
    s = socket.socket(); s.bind(("127.0.0.1", 0)); port = s.getsockname()[1]; s.close()
    srv = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning", access_log=False))
    t = threading.Thread(target=srv.run, daemon=True); t.start()
    while not srv.started: time.sleep(0.05)
    yield f"http://127.0.0.1:{port}"
    srv.should_exit = True; t.join(10)


def local_only(browser, width):
    ctx = browser.new_context(viewport={"width": width, "height": SIZES[width]})
    other = []
    ctx.route("**/*", lambda r: r.continue_() if r.request.url.startswith("http://127.0.0.1:") else (other.append(r.request.url), r.abort()))
    return ctx, other


@pytest.mark.parametrize("width", list(SIZES))
def test_the_header_shows_the_symbol_with_the_name_and_keeps_its_name_colour_focus_and_fit(site, browser, width):
    ctx, other = local_only(browser, width)
    try:
        page = ctx.new_page(); page.goto(site + "/privacy"); page.wait_for_selector("h1")
        link = page.get_by_role("link", name=f"{product.NAME} Demo", exact=True)
        assert link.count() == 1 and link.get_attribute("href") == "/"
        mark = page.locator("a.brand svg.brand-mark")
        box = mark.bounding_box()
        assert box and 26 <= box["height"] <= 30 and abs(box["width"] / box["height"] - 469 / 512) < 0.01, box
        assert mark.get_attribute("aria-hidden") == "true" and mark.get_attribute("focusable") == "false"
        assert page.locator("a.brand .brand-name").evaluate("e => getComputedStyle(e).fontFamily").startswith('"Source Serif"')
        rgb = lambda css: tuple(int(v) for v in css[css.index("(") + 1:css.index(")")].split(",")[:3])
        assert rgb(link.evaluate("e => getComputedStyle(e).color")) == INK, "the link's colour is unchanged"
        shot = mark.screenshot()
        from PIL import Image
        import io
        px = Image.open(io.BytesIO(shot)).convert("RGB")
        w, h = px.size
        assert px.getpixel((w // 8, h // 2)) == (0x24, 0x46, 0x6B), "the D's stem is #24466B"
        page.keyboard.press("Tab"); page.keyboard.press("Tab")                 # the skip link, then the brand link
        focused = page.evaluate("() => { const el = document.activeElement, cs = getComputedStyle(el); return [el.className, cs.outlineStyle, parseFloat(cs.outlineWidth)]; }")
        assert focused[0] == "brand" and focused[1] != "none" and focused[2] >= 2, focused
        row = page.locator(".head-row").bounding_box(); brand_box = page.locator("a.brand").bounding_box()
        assert brand_box["x"] + brand_box["width"] <= row["x"] + row["width"] + 0.5, "the brand fits its row"
        assert page.evaluate("() => document.documentElement.scrollWidth - document.documentElement.clientWidth") == 0, "no sideways scrolling"
        assert other == [] and ctx.cookies() == [] and page.evaluate("() => localStorage.length + sessionStorage.length") == 0
    finally: ctx.close()


@pytest.mark.parametrize("width", list(SIZES))
def test_the_demo_rail_shows_the_symbol_where_the_dd_text_was(site, browser, width):
    ctx, other = local_only(browser, width)
    try:
        page = ctx.new_page(); page.goto(site + "/demo"); page.wait_for_selector("ol#rows li[data-job]")
        mark = page.locator("nav.rail .mark")
        assert mark.inner_text() == product.NAME, "the rail's mark reads as the product's name, never DD"
        sym = page.locator("nav.rail .mark svg.mark-symbol")
        if width >= 1024:
            box, rem = sym.bounding_box(), page.evaluate("() => parseFloat(getComputedStyle(document.documentElement).fontSize)")
            assert box and abs(box["height"] - 1.75 * rem) < 0.5 and abs(box["width"] / box["height"] - 469 / 512) < 0.01, (box, rem)
        else:
            assert not mark.is_visible(), "phones hide the rail's mark, as before"
        assert other == []
    finally: ctx.close()
