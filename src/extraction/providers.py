"""Provider adapters for extraction. One HTTP call per `call()`, classified into a typed outcome; no retries, no fallbacks, no model choice here
(that is chain.py, under the approved policy). A model ID is always pinned; the model the provider says it served must be that model.

Outcomes:
  ok                    a reply text was returned by the pinned model
  rate_limited          429 per-minute/transient (retry_after seconds when the provider says)
  quota_exhausted       429 daily/plan quota (no more calls to this config today)
  auth                  401/403 (key wrong, revoked or not permitted): permanent
  model_not_found       404: permanent; never silently replaced by another model (R8)
  bad_request           400/413/415/422 (e.g. a modality this model does not take): permanent for this input
  server_error          5xx
  timeout, network      no complete answer
  malformed_response    HTTP 200 without the expected envelope (or a blocked/empty candidate)
  model_mismatch        the provider reports serving a different model than the pinned one: the reply is not used
Keys come from the environment variable named by the config and travel in a header, never in a URL, a log or an attempt record."""
import base64, dataclasses, email.utils, json, os, re, time, urllib.parse
import httpx

OFFICIAL = {"gemini": "https://generativelanguage.googleapis.com/v1beta", "groq": "https://api.groq.com/openai/v1", "openai": "https://api.openai.com/v1"}
KINDS = {"gemini": "gemini", "groq": "openai_compat", "openai": "openai_compat"}


@dataclasses.dataclass(frozen=True)
class ModelConfig:
    id: str
    provider: str                     # gemini | groq | openai
    model_id: str
    key_env: str
    supports_pdf: bool = False
    supports_images: bool = False
    purpose: str = "synthetic"


@dataclasses.dataclass(frozen=True)
class Document:
    pages: list | None                # page-tagged text when the file has a text layer (PDF text, CSV); None for a picture or a scan
    blob: bytes | None                # the released bytes, sent only when there is no text layer and the model takes this type
    mime: str | None
    n_pages: int | None


@dataclasses.dataclass(frozen=True)
class CallResult:
    outcome: str
    http_status: int | None = None
    retry_after: float | None = None
    reply: str | None = None
    model_seen: str | None = None
    input_tokens: int | None = None
    output_tokens: int | None = None
    latency_ms: int = 0
    detail: str = ""


class ConfigError(RuntimeError): pass


def base_url(provider: str, env=os.environ) -> str:
    """The official endpoint. An override (MDA_PROVIDER_URL_<PROVIDER>) is accepted only for a loopback test server, so a deployment cannot be
    pointed at another host by configuration."""
    over = env.get(f"MDA_PROVIDER_URL_{provider.upper()}")
    if not over: return OFFICIAL[provider]
    u = urllib.parse.urlsplit(over)
    if u.scheme != "http" or u.hostname not in ("127.0.0.1", "::1", "localhost"): raise ConfigError(f"provider URL override for {provider} must be a loopback http test server")
    return over.rstrip("/")


def _retry_after(r) -> float | None:
    v = r.headers.get("retry-after")
    if v:
        try: return max(0.0, float(v))
        except ValueError:
            try: return max(0.0, email.utils.parsedate_to_datetime(v).timestamp() - time.time())
            except (TypeError, ValueError): pass
    try:
        for d in (r.json().get("error") or {}).get("details") or []:                         # Gemini RetryInfo: {"retryDelay": "17s"}
            m = re.fullmatch(r"(\d+(?:\.\d+)?)s", str(d.get("retryDelay", "")))
            if m: return float(m[1])
    except Exception: pass
    return None


def _quota_exhausted(r) -> bool:
    try: msg = json.dumps(r.json()).lower()
    except Exception: msg = (r.text or "").lower()
    if "per_minute" in msg or "per minute" in msg or "retry in" in msg: return False
    return any(s in msg for s in ("per_day", "perday", "daily", "insufficient_quota", "per day", "tokens per day", "requests per day"))


def classify_http(r) -> CallResult | None:
    s = r.status_code
    if s == 429: return CallResult("quota_exhausted" if _quota_exhausted(r) else "rate_limited", s, _retry_after(r))
    if s in (401, 403): return CallResult("auth", s)
    if s == 404: return CallResult("model_not_found", s)
    if s in (400, 413, 415, 422): return CallResult("bad_request", s, detail=_err_text(r))
    if s >= 500: return CallResult("server_error", s, _retry_after(r))
    if s >= 300: return CallResult("bad_request", s)
    return None


def _err_text(r) -> str:
    try: return str(((r.json() or {}).get("error") or {}).get("message", ""))[:160]
    except Exception: return ""


class Adapter:
    def __init__(self, cfg: ModelConfig, env=os.environ, transport=None):
        if not cfg.model_id or cfg.model_id in ("auto", "latest"): raise ConfigError("a model ID must be pinned")
        if cfg.provider not in OFFICIAL: raise ConfigError(f"unknown provider {cfg.provider!r}")
        self.cfg, self.url = cfg, base_url(cfg.provider, env)
        self._key = env.get(cfg.key_env)
        self._client = httpx.Client(transport=transport, follow_redirects=False)

    def can_take(self, doc: Document) -> bool:
        if doc.pages is not None: return True
        if doc.blob is None: return False
        return (doc.mime == "application/pdf" and self.cfg.supports_pdf) or (bool(doc.mime) and doc.mime.startswith("image/") and self.cfg.supports_images)

    def close(self): self._client.close()

    def call(self, system: str, user: str, doc: Document, timeout: float) -> CallResult:
        if not self._key: return CallResult("auth", None, detail=f"{self.cfg.key_env} is not set")
        t0 = time.monotonic()
        try:
            r = self._post(system, user, doc, timeout)
        except httpx.TimeoutException: return CallResult("timeout", latency_ms=int((time.monotonic() - t0) * 1000))
        except httpx.HTTPError as e: return CallResult("network", latency_ms=int((time.monotonic() - t0) * 1000), detail=type(e).__name__)
        ms = int((time.monotonic() - t0) * 1000)
        bad = classify_http(r)
        if bad: return dataclasses.replace(bad, latency_ms=ms)
        try: text, seen, ti, to = self._unwrap(r.json())
        except Exception as e: return CallResult("malformed_response", r.status_code, latency_ms=ms, detail=type(e).__name__)
        if seen is not None and seen != self.cfg.model_id:
            return CallResult("model_mismatch", r.status_code, model_seen=str(seen)[:80], latency_ms=ms, input_tokens=ti, output_tokens=to)
        return CallResult("ok", r.status_code, reply=text, model_seen=seen, input_tokens=ti, output_tokens=to, latency_ms=ms)


class GeminiAdapter(Adapter):
    def _post(self, system, user, doc, timeout):
        parts = [{"text": user}]
        if doc.pages is None and doc.blob is not None: parts.append({"inline_data": {"mime_type": doc.mime, "data": base64.b64encode(doc.blob).decode()}})
        body = {"system_instruction": {"parts": [{"text": system}]}, "contents": [{"role": "user", "parts": parts}],
                "generationConfig": {"temperature": 0, "responseMimeType": "application/json"}}
        return self._client.post(f"{self.url}/models/{self.cfg.model_id}:generateContent", headers={"x-goog-api-key": self._key}, json=body, timeout=timeout)

    @staticmethod
    def _unwrap(d):
        c = d["candidates"][0]
        if c.get("finishReason") not in (None, "STOP", "MAX_TOKENS"): raise ValueError("candidate blocked")
        text = "".join(p["text"] for p in c["content"]["parts"] if "text" in p)
        if not isinstance(text, str) or not text: raise ValueError("empty")
        u = d.get("usageMetadata") or {}
        return text, d.get("modelVersion"), u.get("promptTokenCount"), u.get("candidatesTokenCount")


class OpenAICompatAdapter(Adapter):
    def _post(self, system, user, doc, timeout):
        content = user
        if doc.pages is None and doc.blob is not None:
            content = [{"type": "text", "text": user}, {"type": "image_url", "image_url": {"url": f"data:{doc.mime};base64,{base64.b64encode(doc.blob).decode()}"}}]
        body = {"model": self.cfg.model_id, "temperature": 0, "response_format": {"type": "json_object"},
                "messages": [{"role": "system", "content": system}, {"role": "user", "content": content}]}
        return self._client.post(f"{self.url}/chat/completions", headers={"Authorization": f"Bearer {self._key}"}, json=body, timeout=timeout)

    @staticmethod
    def _unwrap(d):
        text = d["choices"][0]["message"]["content"]
        if not isinstance(text, str) or not text: raise ValueError("empty")
        u = d.get("usage") or {}
        return text, d.get("model"), u.get("prompt_tokens"), u.get("completion_tokens")


def adapter(cfg: ModelConfig, env=os.environ, transport=None) -> Adapter:
    return (GeminiAdapter if KINDS.get(cfg.provider) == "gemini" else OpenAICompatAdapter)(cfg, env, transport)
