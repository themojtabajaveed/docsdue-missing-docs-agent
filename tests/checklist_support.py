"""Builders for checklist tests: documents in every state the engine can see, written as compactly as the scenarios they express."""
import datetime as dt
from requirements import engine as E, template as T
from requirements.periods import Range

D = dt.date
TPL = T.builtins()
VAT = TPL["vat_quarterly"]
SA = TPL["sole_trader_sa"]
LTD = TPL["ltd_year_end"]
CLIENT = "Marlowe Trading Ltd"
Q1 = Range(D(2026, 1, 1), D(2026, 3, 31))                 # a VAT quarter
TY = Range(D(2025, 4, 6), D(2026, 4, 5))                  # a UK tax year
VAT_FACTS = {"bank_accounts": ["Main current account"], "issued_credit_notes": False, "vat_scheme": "standard"}


def ok(**kw): return E.Field("verified", **kw)


def stmt(i, start, end, to=CLIENT, status="verified", state="extracted", upload="clean", fname=None):
    return E.Document(i, fname or f"statement_{i}.pdf", upload, state, "bank_statement",
                      {"addressed_to": E.Field(status, text=to), "period_start": E.Field(status, date=start), "period_end": E.Field(status, date=end)})


def inv(i, date, to=CLIENT, kind="purchase_invoice", status="verified", alternatives=(), vat=True, state="extracted", upload="clean", fname=None, dup=None):
    return E.Document(i, fname or f"{kind}_{i}.pdf", upload, state, kind,
                      {"addressed_to": E.Field(status, text=to), "document_date": E.Field(status, date=date, alternatives=tuple(alternatives))},
                      vat_number_present=vat, duplicate_of=dup)


def pending(i, upload="clean", state="pending"): return E.Document(i, f"pending_{i}.pdf", upload, state)


def job(docs=(), period=Q1, facts=None, auto=True, links=(), decisions=(), names=(CLIENT,), manual=()):
    return E.Job(period, tuple(names), dict(VAT_FACTS if facts is None else facts), tuple(docs), tuple(links), tuple(decisions), auto, tuple(manual))


def run(docs=(), t=VAT, **kw): return E.evaluate(t, job(docs, **kw))


def item(result, key):
    return next(i for i in result["items"] if i["key"] == key or i["item"] == key and "@" in i["key"] and key == i["item"])


def states(result): return {i["key"]: i["state"] for i in result["items"]}


def sha(t, key): return t.item_sha(key)


def accept(t, key, doc, seq=1, unit=None): return E.Link(unit or key, doc, "accept", sha(t, key), "checked by a person", "u-rev", seq)


def reject(t, key, doc, seq=1, unit=None): return E.Link(unit or key, doc, "reject", sha(t, key), "wrong document", "u-rev", seq)


def decide(t, key, action, seq=1, unit=None): return E.Decision(unit or key, action, sha(t, key), "reason given by a person", "u-rev", seq)


BANK = "bank_statements@main_current_account"
