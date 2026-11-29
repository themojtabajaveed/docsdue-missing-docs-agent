"""Provider-agnostic LLM layer. Pick provider/model in config.yaml or env; code elsewhere never changes.
API keys come from environment variables only (GEMINI_API_KEY, GROQ_API_KEY, OPENAI_API_KEY). Never hard-code or commit keys."""
import os, json, base64, time, httpx

class ProviderError(RuntimeError):
    def __init__(self, status, msg): super().__init__(msg); self.status = status

class ProviderUnavailable(RuntimeError):
    pass

class Provider:
    name = "base"
    supports_images = False          # PNG/JPEG bytes
    supports_pdf = False             # application/pdf bytes
    last_usage = None                # {"input_tokens": int|None, "output_tokens": int|None} from the last successful call, if the API reported it
    def extract(self, system: str, text: str | None, image: bytes | None = None, mime: str | None = None) -> str:
        raise NotImplementedError
    def supports_mime(self, mime):
        """Can this provider be given a document of this MIME type? Text-only input (no mime) is always allowed."""
        if not mime: return True
        if mime == "application/pdf": return bool(getattr(self, "supports_pdf", False))
        if mime.startswith("image/"): return bool(getattr(self, "supports_images", False))
        return False

class Gemini(Provider):
    name = "gemini"
    BASE = "https://generativelanguage.googleapis.com/v1beta"
    DEFAULT_MODEL = "gemini-3.5-flash-lite"      # pinned (R8): no discovery, no silent swap; a 404 is an error, not a cue to pick another model
    REQUEST_TIMEOUT_SECONDS = 20
    MAX_TRANSIENT_RETRIES = 1
    TRANSIENT_RETRY_DELAY_SECONDS = 2
    def __init__(self, model=None, key_env="GEMINI_API_KEY", name="gemini"):
        """model=None means DEFAULT_MODEL. The model is never changed after construction."""
        if model in ("auto", "latest"): raise ValueError("a Gemini model must be pinned; auto-selection is not allowed (R8)")
        self.model, self.name, self.key = model or self.DEFAULT_MODEL, name, os.environ[key_env]
        self.unavailable_reason = None
    def list_models(self):
        """Diagnostics only (the preflight below); never used to choose a model."""
        r = httpx.get(f"{self.BASE}/models", headers={"x-goog-api-key": self.key}, params={"pageSize": 200}, timeout=30)
        r.raise_for_status()
        return [m["name"].split("/", 1)[1] for m in r.json().get("models", []) if "generateContent" in m.get("supportedGenerationMethods", [])]
    @staticmethod
    def _is_quota_exhausted(response):
        """True only for daily/lifetime quota (the key is done for the run).
        Per-minute 429s say 'quota exceeded' too but mention 'per_minute' or 'retry in'; those stay transient."""
        try:
            payload = response.json()
        except Exception:
            payload = {}
        message = json.dumps(payload).lower()
        if "per_minute" in message or "retry in" in message:
            return False
        return "per_day" in message or "daily" in message

    def extract(self, system, text, image=None, mime=None):
        if self.unavailable_reason:
            raise ProviderUnavailable(self.unavailable_reason)

        parts = []
        if text: parts.append({"text": text})
        if image: parts.append({"inline_data": {"mime_type": mime, "data": base64.b64encode(image).decode()}})
        body = {"system_instruction": {"parts": [{"text": system}]}, "contents": [{"parts": parts}],
                "generationConfig": {"temperature": 0, "responseMimeType": "application/json"}}

        for attempt in range(self.MAX_TRANSIENT_RETRIES + 1):
            try:
                r = httpx.post(
                    f"{self.BASE}/models/{self.model}:generateContent",
                    headers={"x-goog-api-key": self.key},
                    json=body,
                    timeout=self.REQUEST_TIMEOUT_SECONDS,
                )
            except httpx.HTTPError as e:
                if attempt < self.MAX_TRANSIENT_RETRIES:
                    time.sleep(self.TRANSIENT_RETRY_DELAY_SECONDS)
                    continue
                raise RuntimeError(f"{type(e).__name__} while calling model={self.model}") from e

            if r.status_code == 429 and self._is_quota_exhausted(r):
                self.unavailable_reason = "quota exhausted"
                raise ProviderUnavailable(self.unavailable_reason)

            if r.status_code in (429, 500, 502, 503, 504) and attempt < self.MAX_TRANSIENT_RETRIES:
                time.sleep(self.TRANSIENT_RETRY_DELAY_SECONDS)
                continue

            break

        if r.status_code >= 400:
            raise ProviderError(r.status_code, f"HTTP {r.status_code} model={self.model}: {r.text[:200]}")
        data = r.json()
        u = data.get("usageMetadata") or {}
        self.last_usage = dict(input_tokens=u.get("promptTokenCount"), output_tokens=u.get("candidatesTokenCount")) if u else None
        return data["candidates"][0]["content"]["parts"][0]["text"]

class OpenAICompat(Provider):
    """OpenAI and Groq (OpenAI-compatible chat completions). Images are sent as data URLs only when vision=True."""
    def __init__(self, base_url, key_env, model, name, vision=False):
        self.base, self.model, self.name, self.key, self.supports_images = base_url, model, name, os.environ[key_env], vision
    def extract(self, system, text, image=None, mime=None):
        if image is not None and not self.supports_mime(mime):
            raise ProviderUnavailable(f"{self.name} cannot read {mime}")
        user = text or ""
        if image is not None:
            user = [{"type": "text", "text": text or "Extract the fields from the attached document."},
                    {"type": "image_url", "image_url": {"url": f"data:{mime};base64,{base64.b64encode(image).decode()}"}}]
        r = httpx.post(f"{self.base}/chat/completions", headers={"Authorization": f"Bearer {self.key}"},
            json={"model": self.model, "temperature": 0, "response_format": {"type": "json_object"},
                  "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}]}, timeout=60)
        if r.status_code >= 400: raise ProviderError(r.status_code, f"HTTP {r.status_code}: {r.text[:200]}")
        data = r.json()
        u = data.get("usage") or {}
        self.last_usage = dict(input_tokens=u.get("prompt_tokens"), output_tokens=u.get("completion_tokens")) if u else None
        return data["choices"][0]["message"]["content"]

def load_input(path):
    """Return (text, image_bytes, mime) for a document file. Images/PDFs go to the model as inline data."""
    import pathlib, mimetypes
    p = pathlib.Path(path); mime = mimetypes.guess_type(p.name)[0] or "application/octet-stream"
    if p.suffix.lower() in (".png", ".jpg", ".jpeg", ".pdf"): return None, p.read_bytes(), mime
    return p.read_text(), None, None

class RegexBaseline(Provider):
    """NOT an LLM. Deterministic parser for the clean synthetic text files. Used to test the eval harness offline
    and as the floor any real model must beat on messy input. Its score on clean text says nothing about LLM accuracy."""
    name = "regex_baseline"
    def extract(self, system, text, image=None, mime=None):
        import re
        t = text or ""; out = {}
        first = t.splitlines()[1].lower().replace(" ", "_") if len(t.splitlines()) > 1 else ""
        out["doc_type"] = first or None
        m = re.search(r"Date: (\d{4}-\d{2}-\d{2})", t); out["date"] = m.group(1) if m else None
        m = re.search(r"Total GBP: ([\d.]+)", t); out["total"] = float(m.group(1)) if m else None
        m = re.search(r"(?:Customer|Supplier): (.+)", t); out["counterparty"] = m.group(1).strip() if m else None
        m = re.search(r"Billed to: (.+)", t); out["addressed_to"] = m.group(1).strip() if m else None
        out["vat_number_present"] = "VAT number:" in t
        out["confidence"] = {k: (0.99 if out.get(k) is not None else 0.0) for k in ("doc_type", "date", "total", "counterparty")}
        return json.dumps(out)

def get_provider(name: str, model: str | None = None) -> Provider:
    if name == "gemini": return Gemini(model)
    if name == "gemini_backup": return Gemini(model or "gemini-3.5-flash-lite", "GEMINI_API_KEY_BACKUP", "gemini_backup")  # second Google account = separate free quota
    if name == "groq": return OpenAICompat("https://api.groq.com/openai/v1", "GROQ_API_KEY", model or "openai/gpt-oss-120b", "groq")
    if name == "groq_vision": return OpenAICompat("https://api.groq.com/openai/v1", "GROQ_API_KEY", model or "qwen/qwen3.8-27b", "groq_vision", vision=True)  # Groq's vision model (preview); check your Groq plan covers it
    if name == "openai": return OpenAICompat("https://api.openai.com/v1", "OPENAI_API_KEY", model or "gpt-4o-mini", "openai")
    if name == "regex_baseline": return RegexBaseline()
    raise ValueError(name)

class FallbackChain(Provider):
    """Try providers in order; failures are logged in self.events. Providers that cannot read images are skipped.
    Circuit breaker: a provider that fails 2 times in a row is switched off - for 65s after rate limits (429/503, per-minute quota),
    for the rest of the run after 404/401/403 (bad model or key). A success resets the count. A 429 also costs at most one short retry inside the provider."""
    supports_images = True
    supports_pdf = True
    def __init__(self, providers, now=time.monotonic):
        self.providers, self.events, self.name = providers, [], "chain(" + ",".join(p.name for p in providers) + ")"
        self.last_used, self.now, self._last_provider = None, now, None
        self.fails, self.off_until = {}, {}
    @property
    def model(self): return ",".join(f"{x.name}={getattr(x, 'model', '?')}" for x in self.providers)
    @property
    def last_usage(self): return getattr(self._last_provider, "last_usage", None)
    def supports_mime(self, mime): return any(p.supports_mime(mime) for p in self.providers)
    def extract(self, system, text, image=None, mime=None):
        last = None
        for p in self.providers:
            if image is not None and not p.supports_mime(mime):
                self.events.append(dict(skipped=p.name, reason=f"no support for {mime}")); continue
            if getattr(p, "unavailable_reason", None):
                self.events.append(dict(skipped=p.name, reason=p.unavailable_reason)); continue
            if self.off_until.get(p.name, 0) > self.now():
                self.events.append(dict(skipped=p.name, reason="circuit open")); continue
            try:
                out = p.extract(system, text, image, mime); json.loads(out); self.last_used, self._last_provider = p.name, p; self.fails[p.name] = 0; return out
            except Exception as e:
                last = e; self.events.append(dict(failed=p.name, error=f"{type(e).__name__}: {str(e)[:200]}"))
                self.fails[p.name] = self.fails.get(p.name, 0) + 1
                st = getattr(e, "status", None)
                if st in (404, 401, 403) and self.fails[p.name] >= 2: self.off_until[p.name] = float("inf")
                elif self.fails[p.name] >= 2: self.off_until[p.name] = self.now() + 65
        if last is None:           # every provider was skipped (unsupported input, open circuit or exhausted quota): nothing was even tried
            raise ProviderUnavailable("no provider could take this input; skipped: " + "; ".join(f"{e['skipped']} ({e['reason']})" for e in self.events[-len(self.providers):] if "skipped" in e))
        raise RuntimeError(f"all providers failed: {last}")

Gemini.supports_images = True
Gemini.supports_pdf = True          # Gemini accepts application/pdf as inline data
RegexBaseline.supports_images = False

def get_chain(spec: str) -> Provider:
    """spec like 'gemini,gemini_backup,groq' (order = priority)"""
    ps = []
    for item in spec.split(","):
        n, _, m = item.strip().partition(":"); ps.append(get_provider(n, m or None))
    return ps[0] if len(ps) == 1 else FallbackChain(ps)


PNG_1PX = base64.b64decode("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg==")
if __name__ == "__main__":
    # Preflight: python src/extract/providers.py   (prints status only, never the keys)
    for env in ("GEMINI_API_KEY", "GEMINI_API_KEY_BACKUP"):
        if env not in os.environ: print(env, "NOT SET"); continue
        g = Gemini(key_env=env)
        try:
            ms = g.list_models(); print(env, "key ok;", len(ms), "models can generateContent; flash:", [m for m in ms if "flash" in m][:8])
            print(" ", env, "TEXT  :", "OK" if json.loads(g.extract('Return JSON {"ok": true}', "ping")) else "?", "using", g.model)
            print(" ", env, "IMAGE :", "OK" if json.loads(g.extract('Return JSON {"ok": true}', "ping", PNG_1PX, "image/png")) else "?", "using", g.model)
        except Exception as e: print(" ", env, "FAILED:", str(e)[:300])
    if "GROQ_API_KEY" in os.environ:
        for nm in ("groq", "groq_vision"):
            q = get_provider(nm)
            try: json.loads(q.extract('Return JSON {"ok": true}', "ping", *( (PNG_1PX, "image/png") if q.supports_images else () ))); print(" ", nm, "OK using", q.model)
            except Exception as e: print(" ", nm, "FAILED:", str(e)[:200])

