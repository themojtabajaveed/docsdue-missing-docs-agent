import pathlib
from streamlit.testing.v1 import AppTest
ROOT = pathlib.Path(__file__).resolve().parents[1]
def test_dashboard_renders_and_approval_needs_name():
    at = AppTest.from_file(str(ROOT / "src/dashboard/app.py"), default_timeout=60).run()
    assert not at.exception
    at.selectbox[0].select("vat02").run(); assert not at.exception
    assert any("March" in t.value or "2026-03" in t.value for t in at.text_area)
    approve = [b for b in at.button if b.label.startswith("Approve")][0]; approve.click().run()   # no name typed
    assert not (ROOT / "outbox" / "vat02.json").exists()
if __name__ == "__main__": test_dashboard_renders_and_approval_needs_name(); print("ok dashboard")
