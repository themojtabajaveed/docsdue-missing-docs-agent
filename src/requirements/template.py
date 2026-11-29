"""Requirement templates: strict loading, validation and content identity.

A template is a list of RECORDS a practice requests for one job period. It is data, reviewed like code: unknown keys are refused, every item
cites a source, automatic matching may only name document types the extractor can return, and wording that reads as a tax conclusion is refused
(R10). A template's identity is the SHA-256 of its canonical JSON, and each item has its own hash, so a decision recorded against an item can be
carried to a new template version only when that item's definition is identical (decision 9)."""
import copy, dataclasses, hashlib, json, pathlib, re
import yaml
from extraction.prompt import DOC_TYPES

HERE = pathlib.Path(__file__).resolve().parent
BUILTIN_DIR = HERE / "templates"
FORMAT = 2
KINDS = ("single", "collection", "coverage", "reviewer_assigned")
PARTIES = ("addressed_to", "issuer", "unverifiable")       # which extracted field (if any) ties a document to the client
DATED = ("in_period", "not_checked", "coverage")
SEVERITIES = ("blocker", "warning")
FACT_TYPES = ("boolean", "choice", "list")
ITEM_FLAGS = ("vat_number_visible",)                        # informational review flags; they never change an item's state
MATCHABLE = tuple(t for t in DOC_TYPES if t != "other")
TOP_KEYS = {"format", "key", "title", "period_kind", "supported_for_pilot", "practitioner_reviewed", "notice", "sources", "facts", "items"}
ITEM_KEYS = {"key", "label", "kind", "doc_types", "party", "dated", "per_account", "source", "severity", "request", "when", "flags", "evidence_hint"}
SOURCE_KEYS = {"id", "title", "url", "supports"}
FACT_KEYS = {"key", "question", "type", "options"}
PLACEHOLDERS = {"period_start", "period_end", "account", "gaps"}
KEY_RE = re.compile(r"^[a-z][a-z0-9_]{1,39}$")
# wording that states a tax outcome rather than a record to collect (R10). Lower-cased substring match on every text field.
ADVICE_WORDS = ("cannot be reclaimed", "cannot reclaim", "can be reclaimed", "can reclaim", "not allowable", "is allowable", "entitled to", "tax deductible",
                "you must pay", "you owe")


class TemplateError(ValueError):
    def __init__(self, problems): super().__init__("; ".join(problems)); self.problems = list(problems)


def canonical(obj) -> bytes: return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")


def sha256(obj) -> str: return hashlib.sha256(canonical(obj)).hexdigest()


@dataclasses.dataclass(frozen=True)
class Template:
    content: dict                 # the validated template, exactly as stored
    sha256: str

    @property
    def key(self): return self.content["key"]

    @property
    def items(self): return self.content["items"]

    @property
    def facts(self): return {f["key"]: f for f in self.content["facts"]}

    @property
    def sources(self): return {s["id"]: s for s in self.content["sources"]}

    def item_sha(self, key: str) -> str:
        return sha256(next(i for i in self.items if i["key"] == key))


def _text_ok(v, lo=1, hi=300) -> bool: return isinstance(v, str) and lo <= len(v.strip()) <= hi and not re.search(r"[\x00-\x1f\x7f]", v)


def validate(t) -> list[str]:
    """Every problem with a template dict (empty = valid). Never raises on bad data, so a bad template is reportable as a whole."""
    p = []
    if not isinstance(t, dict): return ["a template is a mapping"]
    if set(t) - TOP_KEYS: p.append(f"unknown keys: {sorted(set(t) - TOP_KEYS)}")
    for k in sorted(TOP_KEYS - set(t)): p.append(f"missing '{k}'")
    if p: return p
    if t["format"] != FORMAT: p.append(f"format must be {FORMAT}")
    if not (isinstance(t["key"], str) and KEY_RE.match(t["key"])): p.append("key must be lower_snake_case, 2 to 40 characters")
    if not _text_ok(t["title"], 3, 120): p.append("title must be 3 to 120 characters")
    if not _text_ok(t["notice"], 20, 600): p.append("notice must be 20 to 600 characters")
    if t["period_kind"] not in ("uk_tax_year", "vat_quarter", "company_period"): p.append(f"period_kind {t['period_kind']!r} unknown")
    for b in ("supported_for_pilot", "practitioner_reviewed"):
        if not isinstance(t[b], bool): p.append(f"{b} must be true or false")
    srcs = t["sources"] if isinstance(t["sources"], list) else []
    if not srcs: p.append("at least one source is required")
    sids = set()
    for s in srcs:
        if not isinstance(s, dict) or set(s) != SOURCE_KEYS: p.append(f"a source has exactly {sorted(SOURCE_KEYS)}"); continue
        if not KEY_RE.match(str(s["id"])) or s["id"] in sids: p.append(f"source id {s['id']!r} invalid or repeated")
        sids.add(s["id"])
        if not (isinstance(s["url"], str) and re.match(r"^https://www\.gov\.uk/[a-z0-9/_-]+$", s["url"])): p.append(f"source {s['id']}: url must be a gov.uk https page")
        for k in ("title", "supports"):
            if not _text_ok(s[k], 3, 300): p.append(f"source {s['id']}: {k} must be 3 to 300 characters")
    facts = {}
    for f in t["facts"] if isinstance(t["facts"], list) else [None]:
        if not isinstance(f, dict) or not set(f) <= FACT_KEYS or not {"key", "question", "type"} <= set(f): p.append("a fact has key, question, type (and options for a choice)"); continue
        if not KEY_RE.match(str(f["key"])) or f["key"] in facts: p.append(f"fact key {f['key']!r} invalid or repeated")
        if f["type"] not in FACT_TYPES: p.append(f"fact {f['key']}: type must be one of {FACT_TYPES}")
        if (f["type"] == "choice") != ("options" in f): p.append(f"fact {f['key']}: options are given exactly for a choice")
        if f["type"] == "choice" and not (isinstance(f["options"], list) and f["options"] and all(isinstance(o, str) and KEY_RE.match(o) for o in f["options"])):
            p.append(f"fact {f['key']}: options must be lower_snake_case words")
        if not _text_ok(f["question"], 10, 200) or not f["question"].strip().endswith("?"): p.append(f"fact {f['key']}: the question must be a question")
        facts[f["key"]] = f
    items = t["items"] if isinstance(t["items"], list) else []
    if not items: p.append("at least one item is required")
    keys = set()
    for it in items:
        if not isinstance(it, dict): p.append("an item is a mapping"); continue
        k = it.get("key", "?")
        if set(it) - ITEM_KEYS: p.append(f"item {k}: unknown keys {sorted(set(it) - ITEM_KEYS)}")
        if not (isinstance(k, str) and KEY_RE.match(k)) or k in keys: p.append(f"item key {k!r} invalid or repeated")
        keys.add(k)
        kind = it.get("kind")
        if kind not in KINDS: p.append(f"item {k}: kind must be one of {KINDS}"); continue
        for need in ("label", "source", "severity", "request"):
            if need not in it: p.append(f"item {k}: missing '{need}'")
        if not _text_ok(it.get("label", ""), 3, 120): p.append(f"item {k}: label must be 3 to 120 characters")
        if it.get("source") not in sids: p.append(f"item {k}: source {it.get('source')!r} is not declared")
        if it.get("severity") not in SEVERITIES: p.append(f"item {k}: severity must be blocker or warning")
        req = it.get("request", "")
        if not _text_ok(req, 5, 300): p.append(f"item {k}: request must be 5 to 300 characters")
        else:
            used = set(re.findall(r"\{([^{}]*)\}", req))
            if used - PLACEHOLDERS: p.append(f"item {k}: request uses unknown placeholders {sorted(used - PLACEHOLDERS)}")
            if ("account" in used or "gaps" in used) and kind != "coverage": p.append(f"item {k}: {{account}} and {{gaps}} are for coverage items")
        if kind == "reviewer_assigned":
            if set(it) & {"doc_types", "party", "dated", "per_account"}: p.append(f"item {k}: a reviewer-assigned item has no automatic matching (doc_types/party/dated/per_account)")
            if not _text_ok(it.get("evidence_hint", ""), 10, 300): p.append(f"item {k}: a reviewer-assigned item needs an evidence_hint")
        else:
            dts = it.get("doc_types")
            if not (isinstance(dts, list) and dts and len(set(dts)) == len(dts)): p.append(f"item {k}: doc_types must be a non-empty list without repeats")
            else:
                bad = [d for d in dts if d not in MATCHABLE]
                if bad: p.append(f"item {k}: doc_types {bad} are not types the extractor can return (use kind reviewer_assigned)")
            if it.get("party") not in PARTIES: p.append(f"item {k}: party must be one of {PARTIES}")
            if it.get("dated") not in DATED: p.append(f"item {k}: dated must be one of {DATED}")
            if "evidence_hint" in it: p.append(f"item {k}: evidence_hint is only for reviewer-assigned items")
            if (kind == "coverage") != (it.get("dated") == "coverage"): p.append(f"item {k}: coverage items, and only they, are dated by coverage")
            if kind == "coverage" and it.get("per_account") is not True: p.append(f"item {k}: a coverage item is per account (per_account: true)")
            if kind != "coverage" and "per_account" in it: p.append(f"item {k}: per_account is only for coverage items")
            if kind == "coverage" and "bank_accounts" not in facts: p.append(f"item {k}: a coverage item needs the fact 'bank_accounts'")
        for fl in it.get("flags", []) or []:
            if fl not in ITEM_FLAGS: p.append(f"item {k}: flag {fl!r} unknown")
        w = it.get("when")
        if w is not None:
            if not (isinstance(w, dict) and set(w) in ({"fact", "equals"}, {"fact", "in"})): p.append(f"item {k}: when is {{fact, equals}} or {{fact, in}}")
            elif w["fact"] not in facts: p.append(f"item {k}: when names an undeclared fact {w['fact']!r}")
            else:
                f = facts[w["fact"]]; vals = w.get("in", [w.get("equals")])
                if f["type"] == "list": p.append(f"item {k}: a list fact cannot be a condition")
                elif f["type"] == "boolean" and not all(isinstance(v, bool) for v in vals): p.append(f"item {k}: condition on {f['key']} must be true or false")
                elif f["type"] == "choice" and not all(v in f["options"] for v in vals): p.append(f"item {k}: condition on {f['key']} must use its options")
    blob = json.dumps(t, ensure_ascii=False).lower()
    for w_ in ADVICE_WORDS:
        if w_ in blob: p.append(f"wording reads as a tax conclusion: {w_!r} (templates list records to collect; R10)")
    return p


def from_dict(d: dict) -> Template:
    d = copy.deepcopy(d)
    probs = validate(d)
    if probs: raise TemplateError(probs)
    return Template(d, sha256(d))


def load_yaml(text: str) -> Template:
    try: d = yaml.safe_load(text)
    except yaml.YAMLError as e: raise TemplateError([f"not valid YAML: {type(e).__name__}"]) from None
    return from_dict(d)


def builtins() -> dict[str, Template]:
    return {p.stem: load_yaml(p.read_text()) for p in sorted(BUILTIN_DIR.glob("*.yaml"))}
