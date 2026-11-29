"""Strict validation of a model's extraction reply. A reply that fails here is a FAILURE with a reason, never a silently skipped or guessed document."""
import datetime as dt, json, math, re
from dataclasses import dataclass
from prompt import DOC_TYPES

REQUIRED_KEYS = ("doc_type", "date", "total", "counterparty")
DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")


@dataclass(frozen=True)
class Parsed:
    value: dict | None
    error: str | None = None         # "malformed_json" | "not_an_object" | "schema_invalid"
    detail: str = ""


def _num(x): return isinstance(x, (int, float)) and not isinstance(x, bool) and math.isfinite(x)


def schema_problems(obj) -> list[str]:
    p = []
    for k in REQUIRED_KEYS:
        if k not in obj: p.append(f"missing key '{k}'")
    if "doc_type" in obj and (not isinstance(obj["doc_type"], str) or obj["doc_type"] not in DOC_TYPES): p.append(f"doc_type {obj['doc_type']!r} not in vocabulary")
    d = obj.get("date")
    if d is not None:
        if not isinstance(d, str) or not DATE_RE.match(d): p.append(f"date {d!r} is not YYYY-MM-DD")
        else:
            try: dt.date.fromisoformat(d)
            except ValueError: p.append(f"date {d!r} is not a real calendar date")
    t = obj.get("total")
    if t is not None and (not _num(t) or abs(t) >= 1e9): p.append(f"total {t!r} is not a finite number below 1e9")
    for k in ("counterparty", "addressed_to"):
        v = obj.get(k)
        if v is not None and (not isinstance(v, str) or len(v) > 200): p.append(f"{k} is not a string of at most 200 characters")
    if "vat_number_present" in obj and not isinstance(obj["vat_number_present"], bool): p.append("vat_number_present is not a boolean")
    c = obj.get("confidence")
    if c is not None:
        if not isinstance(c, dict): p.append("confidence is not an object")
        else:
            for k, v in c.items():
                if not _num(v) or not 0 <= v <= 1: p.append(f"confidence[{k!r}] is not a number in [0, 1]")
    return p


def parse_reply(raw) -> Parsed:
    if not isinstance(raw, str): return Parsed(None, "malformed_json", f"reply is {type(raw).__name__}, not text")
    try: obj = json.loads(raw)
    except (ValueError, RecursionError) as e: return Parsed(None, "malformed_json", str(e)[:160])
    if not isinstance(obj, dict): return Parsed(None, "not_an_object", f"JSON {type(obj).__name__}")
    problems = schema_problems(obj)
    if problems: return Parsed(None, "schema_invalid", "; ".join(problems)[:300])
    keep = ("doc_type", "date", "total", "counterparty", "addressed_to", "vat_number_present", "confidence")
    return Parsed({k: obj[k] for k in keep if k in obj})
