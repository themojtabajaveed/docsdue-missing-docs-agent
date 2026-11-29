"""Offline tests for FallbackChain fail-fast and circuit breaker (no API keys, no network). Run: python tests/test_chain.py"""
import sys, pathlib, json
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / "src" / "extract"))
from providers import FallbackChain, ProviderError, Provider, Gemini

class Fake(Provider):
    supports_images = True
    def __init__(self, name, status=None): self.name, self.status, self.calls = name, status, 0
    def extract(self, system, text, image=None, mime=None):
        self.calls += 1
        if self.status: raise ProviderError(self.status, f"HTTP {self.status}")
        return json.dumps({"ok": self.name})

def test_404_provider_is_switched_off_for_the_run():
    bad, good = Fake("bk", 404), Fake("groq")
    c = FallbackChain([bad, good])
    for _ in range(10): assert json.loads(c.extract("s", "t"))["ok"] == "groq"
    assert bad.calls == 2, bad.calls   # tried twice, then circuit open
    assert good.calls == 10

def test_429_circuit_reopens_after_cooldown():
    t = [0.0]; lim, good = Fake("gem", 429), Fake("groq")
    c = FallbackChain([lim, good], now=lambda: t[0])
    for _ in range(5): c.extract("s", "t")
    assert lim.calls == 2
    t[0] = 66; lim.status = None
    assert json.loads(c.extract("s", "t"))["ok"] == "gem"

def test_success_resets_failure_count():
    f, g = Fake("gem", 429), Fake("groq"); c = FallbackChain([f, g])
    c.extract("s", "t"); f.status = None; c.extract("s", "t"); f.status = 429; c.extract("s", "t")
    assert f.calls == 3 and c.off_until.get("gem", 0) == 0

def test_all_fail_raises_and_images_skip_text_only():
    c = FallbackChain([Fake("a", 500)]);
    try: c.extract("s", "t"); assert False
    except RuntimeError: pass
    g = Fake("groq"); g.supports_images = False
    c2 = FallbackChain([g])
    try: c2.extract("s", None, b"x", "image/png"); assert False
    except RuntimeError: pass

def test_gemini_is_pinned_and_never_swaps_its_model(monkeypatch_env=None):
    """R8: a 404 is an error, not a cue to list models and pick another one; an unpinned name is refused."""
    import os, providers, pytest
    os.environ["GEMINI_API_KEY"] = "test"
    class R:
        def __init__(s, code, data): s.status_code, s.data, s.text = code, data, ""
        def json(s): return s.data
        def raise_for_status(s): pass
    gets, posts = [], []
    def fake_get(url, **k): gets.append(url); return R(200, {"models": [{"name": "models/gemini-3.8-flash", "supportedGenerationMethods": ["generateContent"]}]})
    def fake_post(url, **k): posts.append(url); return R(404, {"error": {"message": "not found"}})
    old = (providers.httpx.get, providers.httpx.post); providers.httpx.get, providers.httpx.post = fake_get, fake_post
    try:
        g = providers.Gemini()
        assert g.model == providers.Gemini.DEFAULT_MODEL
        with pytest.raises(providers.ProviderError) as e: g.extract("s", "t")
        assert e.value.status == 404
    finally: providers.httpx.get, providers.httpx.post = old
    assert g.model == providers.Gemini.DEFAULT_MODEL and gets == [] and len(posts) == 1 and f"{g.model}:generateContent" in posts[0]
    with pytest.raises(ValueError, match="pinned"): providers.Gemini("auto")

def test_quota_classifier():
    class R:
        def __init__(self, body): self.body = body
        def json(self): return self.body
    per_min = R({"error": {"code": 429, "status": "RESOURCE_EXHAUSTED",
                 "message": "Quota exceeded for metric: generate_requests_per_model_per_minute. Please retry in 32s"}})
    per_day = R({"error": {"code": 429, "status": "RESOURCE_EXHAUSTED",
                 "message": "Quota exceeded for metric: generate_requests_per_model_per_day, limit: 250"}})
    assert Gemini._is_quota_exhausted(per_min) is False
    assert Gemini._is_quota_exhausted(per_day) is True


if __name__ == "__main__":
    for n, f in list(globals().items()):
        if n.startswith("test_"): f(); print("ok", n)


