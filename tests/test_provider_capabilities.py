"""M1 provider capability and usage accounting: which providers may be handed a PDF or image, and that refusals are loud, not silent. Offline."""
import json, pathlib, sys
import pytest
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / "src" / "extract"))
import providers
from providers import FallbackChain, OpenAICompat, Provider, ProviderUnavailable


class Fake(Provider):
    def __init__(self, name, images=False, pdf=False, reply="{}"): self.name, self.supports_images, self.supports_pdf, self.reply, self.calls = name, images, pdf, reply, 0
    def extract(self, system, text, image=None, mime=None): self.calls += 1; return self.reply


def test_supports_mime_table():
    t, v, p = Fake("t"), Fake("v", images=True), Fake("p", images=True, pdf=True)
    assert [x.supports_mime(m) for x in (t, v, p) for m in (None, "image/png", "image/jpeg", "application/pdf", "application/zip")] == \
           [True, False, False, False, False,  True, True, True, False, False,  True, True, True, True, False]


def test_openai_compat_refuses_what_it_cannot_read_and_records_usage(monkeypatch):
    monkeypatch.setenv("K", "test-key-not-real"); sent = []
    class R:
        status_code = 200; text = ""
        def json(self): return {"choices": [{"message": {"content": "{}"}}], "usage": {"prompt_tokens": 11, "completion_tokens": 4}}
    monkeypatch.setattr(providers.httpx, "post", lambda *a, **k: (sent.append(k), R())[1])
    text_only = OpenAICompat("https://x", "K", "m", "textonly"); vision = OpenAICompat("https://x", "K", "m", "vision", vision=True)
    with pytest.raises(ProviderUnavailable): text_only.extract("s", "t", b"png", "image/png")
    with pytest.raises(ProviderUnavailable): vision.extract("s", "t", b"%PDF", "application/pdf")           # vision models here take images, not PDFs
    assert sent == []                                                                                         # refused before any request left the process
    assert vision.extract("s", "t", b"png", "image/png") == "{}" and vision.last_usage == dict(input_tokens=11, output_tokens=4)


def test_chain_routes_pdf_only_to_pdf_capable_providers_and_names_skips():
    vision, pdf = Fake("vision", images=True, reply='{"a": 1}'), Fake("pdf", images=True, pdf=True, reply='{"b": 2}')
    c = FallbackChain([vision, pdf])
    assert c.supports_mime("application/pdf") and json.loads(c.extract("s", "t", b"x", "application/pdf")) == {"b": 2} and vision.calls == 0 and c.last_used == "pdf"
    only_vision = FallbackChain([Fake("v1", images=True), Fake("v2", images=True)])
    assert not only_vision.supports_mime("application/pdf")
    with pytest.raises(ProviderUnavailable, match="no provider could take this input.*v1.*v2"): only_vision.extract("s", "t", b"x", "application/pdf")


def test_chain_usage_comes_from_the_provider_that_answered():
    a, b = Fake("a", images=True), Fake("b", images=True)
    a.extract = lambda *x, **k: (_ for _ in ()).throw(RuntimeError("boom"))
    b.last_usage = dict(input_tokens=5, output_tokens=2); c = FallbackChain([a, b]); c.extract("s", "t")
    assert c.last_usage == dict(input_tokens=5, output_tokens=2) and c.last_used == "b"
