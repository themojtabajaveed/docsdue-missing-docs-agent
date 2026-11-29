import sys, pathlib, json, os
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / "src" / "extract"))
import providers
from providers import FallbackChain, Gemini, Provider, RegexBaseline, get_provider

class Boom(Provider):
    name = "boom"; supports_images = True
    def extract(self, *a, **k): raise RuntimeError("429 RESOURCE_EXHAUSTED daily quota")
class Ok(Provider):
    name = "ok"; supports_images = False
    def extract(self, *a, **k): return json.dumps({"doc_type": "x"})
class Vision(Provider):
    name = "vision"; supports_images = True
    def extract(self, *a, **k): return json.dumps({"doc_type": "img"})

class Response:
    def __init__(self, status_code, body): self.status_code, self.body = status_code, body
    @property
    def text(self): return json.dumps(self.body)
    def json(self): return self.body

def response_ok():
    return Response(200, {"candidates": [{"content": {"parts": [{"text": "{}"}]}}]})

def test_failover_text():
    c = FallbackChain([Boom(), Ok()]); out = c.extract("s", "t")
    assert json.loads(out)["doc_type"] == "x" and c.last_used == "ok" and c.events[0]["failed"] == "boom"
def test_image_skips_text_only():
    c = FallbackChain([Ok(), Vision()]); assert json.loads(c.extract("s", None, b"x", "image/png"))["doc_type"] == "img"
    assert c.events[0]["skipped"] == "ok"
def test_two_gemini_then_text():
    c = FallbackChain([Boom(), Boom(), Ok()]); assert c.extract("s", "t") and c.last_used == "ok" and len(c.events) == 2
def test_all_fail():
    try: FallbackChain([Boom(), Boom()]).extract("s", "t")
    except RuntimeError: return
    raise AssertionError

def test_backup_uses_proven_default_model():
    old = os.environ.get("GEMINI_API_KEY_BACKUP"); os.environ["GEMINI_API_KEY_BACKUP"] = "test"
    try: assert get_provider("gemini_backup").model == "gemini-3.5-flash-lite"
    finally:
        if old is None: os.environ.pop("GEMINI_API_KEY_BACKUP")
        else: os.environ["GEMINI_API_KEY_BACKUP"] = old

def test_quota_exhaustion_disables_gemini_for_rest_of_chain_run():
    old = os.environ.get("GEMINI_API_KEY"); os.environ["GEMINI_API_KEY"] = "test"; calls = []
    real = providers.httpx.post
    def fake_post(*args, **kwargs):
        calls.append((args, kwargs)); return Response(429, {"error": {"message": "You exceeded your current quota, please check your plan and billing details.", "status": "RESOURCE_EXHAUSTED", "details": [{"violations": [{"quotaMetric": "generativelanguage.googleapis.com/generate_requests_per_model_per_day"}]}]}})
    providers.httpx.post = fake_post
    try:
        chain = FallbackChain([Gemini(), Ok()])
        assert json.loads(chain.extract("s", "t"))["doc_type"] == "x"
        assert json.loads(chain.extract("s", "t"))["doc_type"] == "x"
        assert len(calls) == 1 and chain.events[0]["failed"] == "gemini" and chain.events[1]["skipped"] == "gemini"
    finally:
        providers.httpx.post = real
        if old is None: os.environ.pop("GEMINI_API_KEY")
        else: os.environ["GEMINI_API_KEY"] = old

def test_transient_5xx_retries_once_then_succeeds():
    old = os.environ.get("GEMINI_API_KEY"); os.environ["GEMINI_API_KEY"] = "test"; responses = [Response(503, {}), response_ok()]; sleeps = []
    real_post, real_sleep = providers.httpx.post, providers.time.sleep
    def fake_post(*args, **kwargs): return responses.pop(0)
    providers.httpx.post, providers.time.sleep = fake_post, lambda seconds: sleeps.append(seconds)
    try:
        assert Gemini().extract("s", "t") == "{}"
        assert not responses and sleeps == [Gemini.TRANSIENT_RETRY_DELAY_SECONDS]
    finally:
        providers.httpx.post, providers.time.sleep = real_post, real_sleep
        if old is None: os.environ.pop("GEMINI_API_KEY")
        else: os.environ["GEMINI_API_KEY"] = old
if __name__ == "__main__":
    for n, f in list(globals().items()):
        if n.startswith("test_"): f(); print("ok", n)

