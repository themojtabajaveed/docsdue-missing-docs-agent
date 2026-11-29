"""Deterministic checks of a parsed reply against the document's OWN text. This is what decides 'verified', never the model's confidence.

A field is VERIFIED only if all hold:
  the document has a text layer (a picture or a scan has none: no_text_layer),
  the quote occurs on the cited page (quote_not_found; quote_on_other_page if it is elsewhere),
  the reported text occurs inside the quote (text_not_in_quote),
  dates: one unambiguous reading, plausible (ambiguous_date, not_uk_order, impossible_date, unparseable_date, implausible_date),
  amounts: a currency is known and unambiguous, the amount is unambiguous, and that amount appears in the quote (amount_not_in_source),
  no URL, e-mail address or instruction-like text in the value (suspicious_content),
  statement periods: start not after end (period_reversed).
Anything else is NEEDS_REVIEW with its flags; a null field is ABSENT. doc_type is the model's classification: recorded, not verified here
(accepting a document against a requirement is M5, by a human or a reviewed deterministic policy)."""
import dataclasses, datetime as dt, re
from decimal import Decimal
from .normalise import amounts_in, parse_date, parse_money, squash
from .prompt import FIELDS
from .schema import Reply

DATE_FIELDS = ("document_date", "period_start", "period_end")
SUSPICIOUS = re.compile(r"https?://|www\.|[\w.+-]+@[\w-]+\.[\w.-]+|\b(?:ignore|disregard)\b.{0,40}\b(?:instruction|previous|above|prompt)s?\b|\b(?:send|forward|email|e-mail)\b.{0,30}\bto\b",
                        re.I)
EARLIEST = dt.date(2000, 1, 1)


@dataclasses.dataclass(frozen=True)
class Candidate:
    name: str
    status: str                       # verified | needs_review | absent
    original_text: str | None
    page: int | None
    quote: str | None
    value_date: dt.date | None = None
    value_amount: Decimal | None = None
    currency: str | None = None
    value_text: str | None = None
    evidence_verified: bool = False
    flags: tuple = ()
    alternatives: tuple = ()


@dataclasses.dataclass(frozen=True)
class Verified:
    state: str                        # extracted | needs_review
    doc_type: str
    vat_number_present: bool | None
    candidates: tuple
    flags: tuple                      # document-level flags (union of field flags + no_text_layer)


def _check_quote(rep, pages, flags):
    if pages is None: flags.append("no_text_layer"); return False
    q = squash(rep.quote)
    if q not in squash(pages[rep.page - 1]):
        flags.append("quote_on_other_page" if any(q in squash(p) for p in pages) else "quote_not_found"); return False
    if squash(rep.text) not in q: flags.append("text_not_in_quote"); return False
    return True


def check(reply: Reply, pages: list[str] | None, today: dt.date) -> Verified:
    out = []
    for name in FIELDS:
        rep = reply.fields.get(name)
        if rep is None: out.append(Candidate(name, "absent", None, None, None)); continue
        flags: list = []
        ok = _check_quote(rep, pages, flags)
        if SUSPICIOUS.search(rep.text): flags.append("suspicious_content")
        kw = dict(name=name, original_text=rep.text, page=rep.page, quote=rep.quote)
        if name in DATE_FIELDS:
            r = parse_date(rep.text); flags += r.flags
            if r.value and not (EARLIEST <= r.value <= today + dt.timedelta(days=366)): flags.append("implausible_date")
            c = Candidate(**kw, status="", value_date=r.value, alternatives=tuple(a.isoformat() for a in r.alternatives))
        elif name == "total":
            r = parse_money(rep.text); flags += r.flags
            if r.amount is not None and pages is not None and ok and abs(r.amount) not in amounts_in(rep.quote): flags.append("amount_not_in_source")
            c = Candidate(**kw, status="", value_amount=r.amount, currency=r.currency, alternatives=tuple(str(a) for a in r.alternatives))
        else:
            c = Candidate(**kw, status="", value_text=re.sub(r"\s+", " ", rep.text).strip())
        flags = list(dict.fromkeys(flags))
        out.append(dataclasses.replace(c, evidence_verified=ok, flags=tuple(flags), status="verified" if ok and not flags else "needs_review"))
    by = {c.name: c for c in out}
    s, e = by["period_start"], by["period_end"]
    if s.value_date and e.value_date and s.value_date > e.value_date:
        for k in ("period_start", "period_end"):
            by[k] = dataclasses.replace(by[k], status="needs_review", flags=by[k].flags + ("period_reversed",))
    cands = tuple(by[n] for n in FIELDS)
    doc_flags = tuple(dict.fromkeys(f for c in cands for f in c.flags))
    if all(c.status == "absent" for c in cands) and reply.doc_type != "other":      # a business record with nothing found is not 'extracted'
        doc_flags += ("nothing_found",) + (("no_text_layer",) if pages is None else ())
    state = "needs_review" if any(c.status == "needs_review" for c in cands) or "nothing_found" in doc_flags else "extracted"
    return Verified(state, reply.doc_type, reply.vat_number_present, cands, doc_flags)
