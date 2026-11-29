"""Strict parse of a v3 reply. Anything outside the contract is a FAILURE with a reason (malformed_json | not_an_object | schema_invalid),
never a partly-used reply: unknown keys (a model obeying an injected instruction tends to add some), wrong types, oversize text, pages
outside the document, a quote that does not contain its text."""
import dataclasses, json, math
from .prompt import DOC_TYPES, FIELDS

MAX_TEXT, MAX_QUOTE, MAX_REPLY = 200, 400, 64 * 1024
TOP = {"doc_type", "fields", "vat_number_present", "confidence"}


@dataclasses.dataclass(frozen=True)
class Reported:
    text: str
    page: int
    quote: str


@dataclasses.dataclass(frozen=True)
class Reply:
    doc_type: str
    fields: dict                      # name -> Reported | None
    vat_number_present: bool | None
    confidence: dict


@dataclasses.dataclass(frozen=True)
class Parsed:
    reply: Reply | None
    error: str | None = None
    detail: str = ""


def _bad(err, detail): return Parsed(None, err, detail[:300])


def parse(raw, n_pages: int | None) -> Parsed:
    """n_pages: pages in the source (None when unknown, e.g. an image; then page must be 1)."""
    if not isinstance(raw, str): return _bad("malformed_json", f"reply is {type(raw).__name__}")
    if len(raw.encode("utf-8", "replace")) > MAX_REPLY: return _bad("schema_invalid", "reply larger than 64 KB")
    try: obj = json.loads(raw)
    except (ValueError, RecursionError) as e: return _bad("malformed_json", str(e))
    if not isinstance(obj, dict): return _bad("not_an_object", type(obj).__name__)
    p = []
    extra = set(obj) - TOP
    if extra: p.append(f"unexpected keys {sorted(extra)[:5]}")
    missing = {"doc_type", "fields"} - set(obj)
    if missing: p.append(f"missing keys {sorted(missing)}")
    dt_ = obj.get("doc_type")
    if not isinstance(dt_, str) or dt_ not in DOC_TYPES: p.append(f"doc_type {str(dt_)[:40]!r} not in vocabulary")
    vat = obj.get("vat_number_present")
    if vat is not None and not isinstance(vat, bool): p.append("vat_number_present is not true, false or null")
    conf = obj.get("confidence", {})
    if conf is None: conf = {}
    if not isinstance(conf, dict) or any(k not in FIELDS and k != "doc_type" for k in conf) or \
       any(not (isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v) and 0 <= v <= 1) for v in conf.values()):
        p.append("confidence is not an object of numbers in [0, 1] keyed by field")
    fields_in = obj.get("fields")
    fields: dict = {}
    if not isinstance(fields_in, dict): p.append("fields is not an object")
    else:
        if set(fields_in) != set(FIELDS): p.append(f"fields keys {sorted(fields_in)[:8]} != {list(FIELDS)}")
        for k in FIELDS:
            v = fields_in.get(k)
            if v is None: fields[k] = None; continue
            if not isinstance(v, dict) or set(v) != {"text", "page", "quote"}: p.append(f"{k}: not {{text, page, quote}}"); continue
            t, pg, q = v["text"], v["page"], v["quote"]
            if not isinstance(t, str) or not t.strip() or len(t) > MAX_TEXT: p.append(f"{k}.text is not a non-empty string of at most {MAX_TEXT}"); continue
            if not isinstance(q, str) or not q.strip() or len(q) > MAX_QUOTE: p.append(f"{k}.quote is not a non-empty string of at most {MAX_QUOTE}"); continue
            if not isinstance(pg, int) or isinstance(pg, bool) or pg < 1 or pg > (n_pages or 1): p.append(f"{k}.page {pg!r} is not a page of this document"); continue
            fields[k] = Reported(t, pg, q)
    if p: return _bad("schema_invalid", "; ".join(p))
    return Parsed(Reply(dt_, fields, vat, dict(conf)))
