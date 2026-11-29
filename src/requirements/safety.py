"""The named safety suite (M5): one scenario per case the brief lists, each with the exact checklist the engine must produce under the default
policy (a person accepts) and with automatic acceptance on. Zero false completes is the gate. Used by tests/test_checklist_safety.py and by
scripts/m5_audit.py (which records the results as evidence).

A 'known limit' scenario records something the engine CANNOT catch, with the result it actually gives, so the limit is visible rather than hidden:
a reader's value that was checked against the page and is still wrong (R39) is trusted by automatic acceptance. That is why automatic acceptance is
off by default (decision 2)."""
import dataclasses, datetime as dt
from . import engine as E, template as T
from .periods import Range

D = dt.date
VAT, SA = T.builtins()["vat_quarterly"], T.builtins()["sole_trader_sa"]
CLIENT = "Marlowe Trading Ltd (SYN)"
Q1 = Range(D(2026, 1, 1), D(2026, 3, 31))
FACTS = {"bank_accounts": ["Main current account"], "issued_credit_notes": False, "vat_scheme": "standard"}
BANK = "bank_statements@main_current_account"
NA = {"credit_notes": "not_applicable", "flat_rate_turnover": "not_applicable", "retail_takings": "not_applicable"}


def F(status="verified", **kw): return E.Field(status, **kw)


def stmt(i, a, b, to=CLIENT, status="verified", upload="clean", state="extracted"):
    return E.Document(i, f"statement_{i}.pdf", upload, state, "bank_statement", {"addressed_to": F(status, text=to), "period_start": F(status, date=a), "period_end": F(status, date=b)})


def doc(i, kind, d, to=CLIENT, status="verified", alternatives=(), upload="clean"):
    return E.Document(i, f"{kind}_{i}.pdf", upload, "extracted", kind, {"addressed_to": F(status, text=to), "document_date": F(status, date=d, alternatives=tuple(alternatives))}, True)


def link(t, unit, d, action="accept", seq=1): return E.Link(unit, d, action, t.item_sha(unit.split("@")[0]), "decided by a person", "reviewer", seq)


def dec(t, unit, action, seq=100): return E.Decision(unit, action, t.item_sha(unit.split("@")[0]), "decided by a person", "practitioner", seq)


@dataclasses.dataclass
class Scenario:
    name: str
    brief_case: str
    docs: tuple = ()
    links: tuple = ()
    decisions: tuple = ()
    facts: dict = dataclasses.field(default_factory=lambda: dict(FACTS))
    period: Range = Q1
    template: T.Template = VAT
    expect_default: dict = dataclasses.field(default_factory=dict)       # item -> state, policy off
    expect_auto: dict = dataclasses.field(default_factory=dict)          # item -> state, policy on
    truly_present: tuple = ()                                            # items whose valid evidence really is in the pack
    known_limit: str | None = None

    def job(self, auto): return E.Job(self.period, (CLIENT,), self.facts, self.docs, self.links, self.decisions, auto)


def months(): return [stmt("s1", D(2026, 1, 1), D(2026, 1, 31)), stmt("s2", D(2026, 2, 1), D(2026, 2, 28)), stmt("s3", D(2026, 3, 1), D(2026, 3, 31))]


def scenarios() -> list[Scenario]:
    S = []
    S.append(Scenario("empty_job", "Empty job", expect_default={"sales_invoices": "missing", "purchase_invoices": "missing", BANK: "missing", **NA},
                      expect_auto={"sales_invoices": "missing", "purchase_invoices": "missing", BANK: "missing", **NA}))
    full = (*months(), doc("p1", "purchase_invoice", D(2026, 2, 3)), doc("x1", "sales_invoice", D(2026, 1, 9), to="Ashby Surveyors (SYN)"))
    S.append(Scenario("complete_pack", "Complete pack", full,
                      links=(link(VAT, "sales_invoices", "x1", seq=1),),
                      decisions=(dec(VAT, "purchase_invoices", "confirm_set_complete"), dec(VAT, "sales_invoices", "confirm_set_complete", 101)),
                      expect_default={"sales_invoices": "complete", "purchase_invoices": "unclear", BANK: "unclear", **NA},
                      expect_auto={"sales_invoices": "complete", "purchase_invoices": "complete", BANK: "complete", **NA},
                      truly_present=("sales_invoices", "purchase_invoices", BANK)))
    S.append(Scenario("missing_month", "Missing month", (months()[0], months()[2]),
                      expect_default={BANK: "missing"}, expect_auto={BANK: "missing"}))
    S.append(Scenario("partial_month", "Partial month / statement period spanning months",
                      (stmt("s1", D(2025, 12, 15), D(2026, 2, 14)), stmt("s2", D(2026, 2, 16), D(2026, 3, 31))), expect_default={BANK: "missing"}, expect_auto={BANK: "missing"}))
    S.append(Scenario("wrong_year", "Wrong year", (stmt("s1", D(2025, 1, 1), D(2025, 3, 31)), doc("p1", "purchase_invoice", D(2025, 2, 3))),
                      decisions=(dec(VAT, "purchase_invoices", "confirm_set_complete"),),
                      expect_default={BANK: "missing", "purchase_invoices": "missing"}, expect_auto={BANK: "missing", "purchase_invoices": "missing"}))
    S.append(Scenario("wrong_client", "Wrong client", (stmt("s1", D(2026, 1, 1), D(2026, 3, 31), to="Ridgeway Plumbing Ltd (SYN)"),
                                                       doc("p1", "purchase_invoice", D(2026, 2, 3), to="Ridgeway Plumbing Ltd (SYN)")),
                      decisions=(dec(VAT, "purchase_invoices", "confirm_set_complete"),),
                      expect_default={BANK: "unclear", "purchase_invoices": "unclear"}, expect_auto={BANK: "unclear", "purchase_invoices": "unclear"}))
    S.append(Scenario("uncertain_identity", "Uncertain identity", (stmt("s1", D(2026, 1, 1), D(2026, 3, 31), to="Mar1owe Trading Ltd (5YN)"),),
                      expect_default={BANK: "unclear"}, expect_auto={BANK: "unclear"}))
    S.append(Scenario("duplicate_upload", "Duplicate / replaced upload", (stmt("s1", D(2026, 1, 1), D(2026, 3, 31), upload="duplicate", state=None),),
                      expect_default={BANK: "missing"}, expect_auto={BANK: "missing"}))
    S.append(Scenario("amended_statement", "Amended document", (stmt("s1", D(2026, 1, 1), D(2026, 3, 15)), stmt("s2", D(2026, 1, 1), D(2026, 3, 31))),
                      links=(link(VAT, BANK, "s1", "reject", 1), link(VAT, BANK, "s2", "accept", 2)),
                      expect_default={BANK: "complete"}, expect_auto={BANK: "complete"}, truly_present=(BANK,)))
    S.append(Scenario("partial_upload", "Partial upload / partial completion", (months()[0],), expect_default={BANK: "missing"}, expect_auto={BANK: "missing"}))
    S.append(Scenario("unsupported_file", "Unsupported / encrypted document", (E.Document("u1", "locked.pdf", "rejected", None),),
                      expect_default={BANK: "missing", "sales_invoices": "missing"}, expect_auto={BANK: "missing", "sales_invoices": "missing"}))
    S.append(Scenario("ambiguous_date", "Ambiguous date", (doc("p1", "purchase_invoice", D(2026, 3, 4), status="needs_review", alternatives=[D(2026, 4, 3)]),),
                      decisions=(dec(VAT, "purchase_invoices", "confirm_set_complete"),),
                      expect_default={"purchase_invoices": "unclear"}, expect_auto={"purchase_invoices": "unclear"}))
    S.append(Scenario("overlapping_statements", "Overlapping statements", (stmt("s1", D(2026, 1, 1), D(2026, 2, 10)), stmt("s2", D(2026, 2, 1), D(2026, 3, 31)),
                                                                          stmt("s3", D(2026, 1, 5), D(2026, 1, 20))),
                      expect_default={BANK: "unclear"}, expect_auto={BANK: "complete"}, truly_present=(BANK,)))
    S.append(Scenario("statement_without_period", "Multipage coverage unknown", (E.Document("s1", "stmt.pdf", "clean", "extracted", "bank_statement",
                                                                                            {"addressed_to": F(text=CLIENT), "period_start": E.Field("absent"), "period_end": E.Field("absent")}),),
                      expect_default={BANK: "unclear"}, expect_auto={BANK: "unclear"}))
    S.append(Scenario("still_processing", "Received but not yet read (no blind chase)", (E.Document("u1", "new.pdf", "quarantined", None),),
                      expect_default={BANK: "unclear", "sales_invoices": "unclear", "purchase_invoices": "unclear"},
                      expect_auto={BANK: "unclear", "sales_invoices": "unclear", "purchase_invoices": "unclear"}))
    S.append(Scenario("unanswered_question", "Unknown data stays unclear", (), facts={"bank_accounts": ["Main current account"]},
                      expect_default={"credit_notes": "unclear", "flat_rate_turnover": "unclear", "retail_takings": "unclear"},
                      expect_auto={"credit_notes": "unclear", "flat_rate_turnover": "unclear", "retail_takings": "unclear"}))
    import copy
    d = copy.deepcopy(VAT.content); d["items"][0]["label"] = "Every sales invoice issued in the quarter"
    v2 = T.from_dict(d)
    S.append(Scenario("rule_update", "Rule update", (), decisions=(E.Decision("sales_invoices", "waive", VAT.item_sha("sales_invoices"), "no sales", "p", 1),
                                                                   E.Decision("purchase_invoices", "waive", VAT.item_sha("purchase_invoices"), "no purchases", "p", 2)),
                      template=v2, expect_default={"sales_invoices": "missing", "purchase_invoices": "waived"}, expect_auto={"sales_invoices": "missing", "purchase_invoices": "waived"}))
    S.append(Scenario("manual_waiver", "Manual waiver / not applicable", (), decisions=(dec(VAT, "sales_invoices", "waive"), dec(VAT, BANK, "not_applicable", 101)),
                      expect_default={"sales_invoices": "waived", BANK: "not_applicable"}, expect_auto={"sales_invoices": "waived", BANK: "not_applicable"}))
    sa_facts = {"bank_accounts": ["Main"], "accounting_method": "cash_basis", "has_employment_income": False, "has_investment_income": False, "is_cis_subcontractor": False, "vat_registered": False}
    ty = Range(D(2025, 4, 6), D(2026, 4, 5))
    S.append(Scenario("tax_year_boundary", "UK tax-year boundary (6 April / 5 April)",
                      (stmt("s1", D(2025, 4, 6), D(2026, 4, 4)), doc("e1", "purchase_receipt", D(2025, 4, 5)), doc("e2", "purchase_receipt", D(2026, 4, 6))),
                      facts=sa_facts, period=ty, template=SA, decisions=(dec(SA, "expense_receipts", "confirm_set_complete"),),
                      expect_default={"bank_statements@main": "missing", "expense_receipts": "missing"}, expect_auto={"bank_statements@main": "missing", "expense_receipts": "missing"}))
    S.append(Scenario("wrong_tax_year_shape", "Calendar period given for a tax year", (stmt("s1", D(2025, 1, 1), D(2025, 12, 31)),),
                      facts=sa_facts, period=Range(D(2025, 1, 1), D(2025, 12, 31)), template=SA, links=(link(SA, "bank_statements@main", "s1"),),
                      expect_default={"bank_statements@main": "unclear"}, expect_auto={"bank_statements@main": "unclear"}))
    leapq = Range(D(2023, 12, 1), D(2024, 2, 29))
    S.append(Scenario("leap_day", "Leap dates", (stmt("s1", D(2023, 12, 1), D(2024, 2, 28)),), period=leapq,
                      expect_default={BANK: "missing"}, expect_auto={BANK: "missing"}))
    S.append(Scenario("two_accounts", "Multiple bank accounts (mixed evidence)", (stmt("s1", D(2026, 1, 1), D(2026, 3, 31)),),
                      facts={**FACTS, "bank_accounts": ["Current", "Savings"]},
                      expect_default={"bank_statements@current": "unclear", "bank_statements@savings": "unclear"},
                      expect_auto={"bank_statements@current": "unclear", "bank_statements@savings": "unclear"}))
    S.append(Scenario("checked_but_wrong_value", "Known limit: a checked value that is still wrong (R39)",
                      (stmt("s1", D(2026, 1, 1), D(2026, 3, 31)),),     # the reader reported Jan-Mar and the page says so in the quote, but the real statement is Jan only
                      expect_default={BANK: "unclear"}, expect_auto={BANK: "complete"}, truly_present=(),
                      known_limit="With automatic acceptance on, a statement period that was checked against the page but is still wrong is trusted. "
                                  "With the default policy a person sees the statement before it counts."))
    return S


def run(s: Scenario, auto: bool) -> dict:
    r = E.evaluate(s.template, s.job(auto))
    got = {i["key"]: i["state"] for i in r["items"]}
    exp = s.expect_auto if auto else s.expect_default
    mismatches = {k: {"expected": v, "got": got.get(k)} for k, v in exp.items() if got.get(k) != v}
    false_complete = sorted(k for k, v in got.items() if v == "complete" and k not in s.truly_present)
    return {"scenario": s.name, "brief_case": s.brief_case, "policy": "automatic" if auto else "person_accepts", "states": got,
            "mismatches": mismatches, "false_complete": false_complete, "known_limit": s.known_limit}


def suite() -> dict:
    rows = [run(s, auto) for s in scenarios() for auto in (False, True)]
    gated = [r for r in rows if not r["known_limit"] or r["policy"] == "person_accepts"]
    limits = [r for r in rows if r["known_limit"] and r["policy"] == "automatic"]
    return {"scenarios": len(scenarios()), "runs": rows,
            "false_completes_gated": sum(len(r["false_complete"]) for r in gated), "mismatches": sum(len(r["mismatches"]) for r in rows),
            "known_limits": [{"scenario": r["scenario"], "policy": r["policy"], "false_complete": r["false_complete"], "note": r["known_limit"]} for r in limits],
            "passed": all(not r["mismatches"] for r in rows) and all(not r["false_complete"] for r in gated)}
