"""The queue detail card's "Reading the document's extracted values…" line, in Chromium at 390 px and 1280 px (branch demo-loading-line-fix).

renderPreview (src/api/static/review/app.js) shows that line only when the extraction takes longer than a second (UX P1.3, later()).
When the extraction answered first, the discarded timer still fired and appended the line under the finished values, where it stayed.
Each path holds the first row's extraction request and answers it before or after the one-second mark, with values or with an error:
the card must end with the values and no loading line, and the line may appear only while the request is still waiting."""
import pytest
from test_sample_demo_browser import public                                       # noqa: F401 (fixture)
from test_staff_ui_browser import browser                                        # noqa: F401 (fixture)
from test_handoff_ui_browser import guarded
from test_upload_page_browser import WIDTHS

LOADING = "#pv-box .loading"
PATHS = {"fast": (False, False), "slow": (True, False), "error_fast": (False, True), "error_slow": (True, True)}


@pytest.mark.parametrize("path", list(PATHS))
@pytest.mark.parametrize("width", list(WIDTHS))
def test_the_queue_detail_loading_line_never_outlives_the_extraction(public, browser, width, path):
    base, _ = public
    slow, fails = PATHS[path]
    ctx, net = guarded(browser, width)
    try:
        page, held = ctx.new_page(), []
        page.route("**/documents/*/extraction", lambda route: held.append(route))  # held here, answered by the test below
        page.goto(base + "/demo#/queue"); page.wait_for_selector("ol#rows li[data-job]")
        while not held: page.wait_for_timeout(10)
        if slow: page.wait_for_selector(LOADING)                                   # past the one-second mark: the line is shown while waiting
        else: assert page.locator(LOADING).count() == 0, "nothing appears for a wait under a second"
        for route in held:
            if fails: route.fulfill(status=500, content_type="application/json", body='{"error":"server_error"}')
            else: route.continue_()
        page.wait_for_selector("#pv-box >> text=Source: statement_s1.pdf")
        assert page.locator("#pv-box .compare").count() == 1
        if fails: assert "—" in page.locator("#pv-box .compare").text_content()
        else: assert "Statement period" in page.locator("#pv-box .compare").text_content()
        page.wait_for_timeout(1500)                                                # past any one-second timer still running
        assert page.locator(LOADING).count() == 0, "the loading line outlived the extraction (" + path + ")"
        assert "Reading the document" not in page.locator("#pv-box").text_content()
        assert net["blocked"] == []
    finally: ctx.close()
