"""Evaluation of the M4 extraction path (prompt v3, schema v3, deterministic evidence checks). Same manifests, guards, ledger and scoring as M1, with
three differences that are the point of M4:
  * the document goes to the model exactly as extraction sends it: its own text layer (text files, CSV, PDF text read in the sandbox) between the
    untrusted-document markers, or, for a picture or a scan, the file itself;
  * the reply is parsed strictly (extraction.schema) and every value is checked against the document's own text (extraction.verify);
  * a document counts as AUTO-ACCEPTED only when that deterministic verification passed (state 'extracted'), never on the model's confidence.
Runs go to evals/m4/runs. The report records schema_version 3, the v3 prompt hash and whether the endpoint was the provider's own or a loopback
test server: python -m extraction.ops approve-config checks all of that before a config can be approved on a run."""
import json, os, time
from extraction import prompt as p3, providers as xp, schema as xs, verify as xv
from extraction.normalise import parse_date
from . import ROOT, inputs, manifest

RUNS = ROOT / "evals" / "m4" / "runs"
KEY_ENV = {"gemini": "GEMINI_API_KEY", "groq": "GROQ_API_KEY", "openai": "OPENAI_API_KEY"}
CAPS = {"gemini": (True, True), "groq": (False, False), "openai": (False, True)}


class V3Provider:
    """One pinned adapter (no fallback: an evaluation measures one model). `name` and `model` feed the report meta."""
    def __init__(self, spec, env=os.environ):
        items = [i.strip() for i in spec.split(",")]
        if len(items) != 1: raise SystemExit("a v3 evaluation measures one pinned model: no fallback chain")
        name, _, model = items[0].partition(":")
        if name not in KEY_ENV: raise SystemExit(f"provider '{name}' has no M4 adapter (gemini, groq, openai)")
        if not env.get(KEY_ENV[name]): raise SystemExit(f"missing credential: environment variable {KEY_ENV[name]} is not set (name only; values are never printed)")
        pdf, img = CAPS[name]
        self.cfg = xp.ModelConfig("eval", name, model, KEY_ENV[name], pdf, img)
        try: self.adapter = xp.adapter(self.cfg, env)
        except xp.ConfigError as e: raise SystemExit(str(e))
        self.name, self.model = name, model
        self.endpoint = "official" if xp.base_url(name, env) == xp.OFFICIAL[name] else "loopback_test"
        self.models_seen = set()


def text_layer(data, pf):
    if pf.modality == "text": return [data.decode("utf-8")]
    if pf.mime == "application/pdf":
        from intake import sandbox
        v, pages = sandbox.text_layer(data)
        return pages
    return None


def to_v2(reply, v) -> dict:
    """The scoring view of a v3 result (the M1 metrics compare these keys with the labels). Values come from OUR readings, not the model's."""
    by = {c.name: c for c in v.candidates}
    t = by["total"].value_amount
    out = dict(doc_type=reply.doc_type, date=by["document_date"].value_date.isoformat() if by["document_date"].value_date else None,
               total=float(t) if t is not None else None, counterparty=by["counterparty"].value_text, addressed_to=by["addressed_to"].value_text,
               confidence={"doc_type": reply.confidence.get("doc_type", 0) or 0, "date": reply.confidence.get("document_date", 0) or 0,
                           "total": reply.confidence.get("total", 0) or 0, "counterparty": reply.confidence.get("counterparty", 0) or 0})
    if reply.vat_number_present is not None: out["vat_number_present"] = reply.vat_number_present
    return out


def run_one(d, provider: V3Provider, root, live_sleep=0.0, today=None):
    import datetime as dt
    today = today or dt.datetime.now(dt.timezone.utc).date()
    data = (root / d["path"]).read_bytes()
    pf = inputs.check_bytes(data)
    row = dict(id=d["id"], call=None, preflight=dict(ok=pf.ok, modality=pf.modality, mime=pf.mime, pages=pf.pages, reason=pf.reason, detail=pf.detail),
               sent_sha256=None, bytes_sent=None, mime_sent=None, raw_reply=None, error=None, latency_ms=None, usage=None, events=[], provider_used=None, v3=None)
    if not pf.ok: row["call"] = "preflight_refused"; return row
    try: pages = text_layer(data, pf)
    except Exception as e:
        row.update(call="exception", error={"class": "text_layer_failed", "type": type(e).__name__, "message": str(e)[:200]}); return row
    doc = xp.Document(pages, None if pages is not None else data, pf.mime if pf.modality != "text" else None, len(pages) if pages is not None else pf.pages)
    if not provider.adapter.can_take(doc):
        row.update(call="provider_cannot_take_input", error={"class": "provider_cannot_take_input", "type": "Unsupported", "message": f"{provider.name} does not take {pf.mime}; nothing was sent"})
        return row
    row.update(sent_sha256=manifest.sha256_bytes(data), bytes_sent=len(data), mime_sent=pf.mime or "text/plain", sent_form="text_layer" if pages is not None else "file")
    t0, r = time.perf_counter(), None
    for attempt in range(2):                                            # one retry, only for a short rate limit or a transient error
        r = provider.adapter.call(p3.SYSTEM, p3.frame(pages), doc, timeout=45)
        row["events"].append({"outcome": r.outcome, "http_status": r.http_status})
        if r.outcome in ("rate_limited", "server_error", "timeout", "network") and attempt == 0 and (r.retry_after or 0) <= 60:
            time.sleep(r.retry_after if r.retry_after is not None else 2.0); continue
        break
    row["latency_ms"] = round((time.perf_counter() - t0) * 1000, 1)
    if r.outcome != "ok":
        row.update(call="exception", error={"class": "provider_unavailable" if r.outcome in ("quota_exhausted", "auth") else "http_error" if r.http_status else r.outcome,
                                            "type": r.outcome, "message": r.detail[:200], "http_status": r.http_status, "model_seen": r.model_seen})
        if live_sleep: time.sleep(live_sleep)
        return row
    if r.model_seen: provider.models_seen.add(r.model_seen)
    row["usage"] = dict(input_tokens=r.input_tokens, output_tokens=r.output_tokens)
    row["provider_used"] = provider.name; row["raw_v3_reply"] = r.reply
    parsed = xs.parse(r.reply, doc.n_pages)
    if parsed.reply is None:
        row.update(call="ok", raw_reply=json.dumps({"_invalid_v3_reply": parsed.error}), v3=dict(state="invalid", error=parsed.error, detail=parsed.detail[:200]))
    else:
        v = xv.check(parsed.reply, pages, today)
        row.update(call="ok", raw_reply=json.dumps(to_v2(parsed.reply, v)),
                   v3=dict(state=v.state, flags=list(v.flags), fields={c.name: dict(status=c.status, flags=list(c.flags), verified=c.evidence_verified) for c in v.candidates}))
    if live_sleep: time.sleep(live_sleep)
    return row


def meta_extra(provider: V3Provider) -> dict:
    seen = sorted(provider.models_seen)
    return dict(schema_version=p3.SCHEMA_VERSION, endpoint=provider.endpoint, prompt=dict(version=p3.PROMPT_VERSION, system_sha256=p3.PROMPT_SHA256),
                model_ids=seen[0] if len(seen) == 1 else (",".join(seen) if seen else provider.model), pinned_model=provider.model,
                acceptance="deterministic evidence verification (state 'extracted'); model confidence is not used")
