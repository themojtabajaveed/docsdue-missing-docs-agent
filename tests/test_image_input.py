import sys, os, pathlib, json
ROOT = pathlib.Path(__file__).resolve().parents[1]; sys.path.insert(0, str(ROOT / "src" / "extract"))
import providers

def test_gemini_sends_inline_image(monkeypatch=None):
    os.environ["GEMINI_API_KEY"] = "test"; sent = {}
    class R:
        status_code = 200
        def raise_for_status(self): pass
        def json(self): return {"candidates": [{"content": {"parts": [{"text": "{}"}]}}]}
    def fake_post(url, headers=None, json=None, timeout=None): sent.update(url=url, body=json); return R()
    real = providers.httpx.post; providers.httpx.post = fake_post
    try:
        text, img, mime = providers.load_input(ROOT / "data" / "evalset" / "doc30_sales_invoice_clean_img.png")
        providers.Gemini().extract("sys", "read it", img, mime)
    finally: providers.httpx.post = real
    parts = sent["body"]["contents"][0]["parts"]
    assert text is None and mime == "image/png" and any("inline_data" in p for p in parts)
    assert "key=" not in sent["url"]   # key travels in header, not URL
if __name__ == "__main__": test_gemini_sends_inline_image(); print("ok image input")
