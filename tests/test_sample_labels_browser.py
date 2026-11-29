"""The "Sample data" label on every screen of the hands-on demo, in Chromium at 390 px and 1280 px (branch demo-sample-labels).

Every demo screen (review queue, clients, chase drafts, history, evidence review, chase draft) shows a visible label that starts "Sample data",
the chase draft's checklist source card carries its own short "Sample data" label, the proof chain keeps its "(SYNTHETIC)" names after an
approval, and no screen scrolls sideways. The label comes from app.js (sampleLabel) and appears only in the public demo."""
import json, pathlib
import pytest
from test_sample_demo_browser import public                                       # noqa: F401 (fixture)
from test_staff_ui_browser import browser, no_sideways                           # noqa: F401 (fixtures)
from test_handoff_ui_browser import guarded
from test_upload_page_browser import WIDTHS

ROOT = pathlib.Path(__file__).resolve().parents[1]
SNAP = json.loads((ROOT / "src/public/demo_snapshot/index.json").read_text())
CASE = {c["id"]: c["job_id"] for c in SNAP["cases"]}


@pytest.mark.parametrize("width", list(WIDTHS))
def test_every_demo_screen_shows_the_sample_data_label(public, browser, width):
    base, _ = public
    ctx, net = guarded(browser, width)
    try:
        page = ctx.new_page()
        for route in ("#/queue", "#/clients", "#/drafts", "#/history", f"#/job/{CASE['DD-06']}/review", f"#/job/{CASE['DD-01']}/draft"):
            page.goto(base + "/demo" + route); page.wait_for_selector("[data-sample-label]")
            label = page.locator("[data-sample-label]").first
            assert label.is_visible() and label.inner_text().startswith("Sample data"), route
            no_sideways(page)
        page.click("text=Make a draft from the checklist")
        source = page.locator("section[aria-label='Checklist source']")
        source.wait_for()
        assert source.locator("[data-sample-label]").inner_text() == "Sample data"
        page.click("[data-verb='approve']"); page.wait_for_selector("text=Approved (done)")
        assert "(SYNTHETIC)" in page.locator("#chain").inner_text(), "the proof chain keeps its synthetic names"
        no_sideways(page)
        assert net["blocked"] == []
    finally: ctx.close()
