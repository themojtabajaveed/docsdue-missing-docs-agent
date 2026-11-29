"""Chase-email drafting machinery. DRAFTS ONLY. This module has no send function and never will:
sending happens outside, after a human approves a draft. Deterministic templates (no LLM) so every word is reviewable.
An LLM may later polish tone, but only on the draft, and the approval gate stays."""
import json, pathlib, datetime as dt
from dataclasses import dataclass, field, asdict

# Plain-English request per rule id. Keep short, specific, no jargon, no tax advice.
ASK = {
    "bank_statements": "your business bank statements{detail}",
    "sales_records": "copies of your sales invoices or a record of what you earned",
    "sales_invoices": "copies of the sales invoices you issued",
    "expense_receipts": "receipts or invoices for your business expenses",
    "purchase_docs": "invoices or receipts for what the business bought",
    "purchase_invoices": "purchase invoices from your suppliers{detail}",
    "personal_employment_income": "your P60 (or P45) for the tax year",
    "dividend_interest": "any dividend vouchers or bank interest certificates",
    "cis_statements": "your CIS payment and deduction statements",
    "traditional_extras": "your list of money owed to you and by you, and the year-end stock value",
    "loans": "the lender or bank statement for the business loan",
    "directors_loan": "your director's loan account record",
    "assets": "the invoice for the equipment or vehicle you bought",
    "stock": "your year-end stock count",
    "payroll": "your payroll summary for the period",
    "dividends": "dividend vouchers for dividends paid",
    "prior_year_accounts": "last year's filed accounts",
    "credit_notes": "any credit notes you issued",
    "flat_rate": "your flat-rate scheme turnover record",
    "retail_takings": "your daily takings records",
}
PERIOD_WORD = {"sole_trader_sa": "your Self Assessment return", "ltd_year_end": "your company's year-end accounts",
               "vat_quarterly": "your VAT return"}
SYNTH_BANNER = "[SYNTHETIC DEMO - not a real client or accountant]"

def item_line(r):
    detail = ""
    if r["status"] == "missing" and r["detail"].startswith("months missing"):
        detail = " for " + r["detail"].split(": ", 1)[1]
    elif r["status"] == "unclear":
        detail = f" (we could not read a VAT number on one: {r['detail'].split(': ', 1)[-1]}; a clearer copy please)"
    return ASK.get(r["rule"], r["label"]).format(detail=detail)

def missing_items(results):
    """Only blocker/warning items that are missing or unclear. Complete items are never chased."""
    return [r for r in results if r["status"] in ("missing", "unclear")]

def draft(client_name, client_type, results, firm="Your accountant", synthetic=True):
    items = missing_items(results)
    if not items: return None
    first = client_name.split(" (")[0].split()[0]
    lines = "\n".join(f"  - {item_line(r)}" for r in items)
    body = (f"Hi {first},\n\nThanks for sending your documents so far. To finish {PERIOD_WORD[client_type]} we still need:\n\n"
            f"{lines}\n\nYou can reply to this email with photos or PDFs. If something doesn't exist, just tell us and we'll note it.\n\n"
            f"Many thanks,\n{firm}")
    if synthetic: body = SYNTH_BANNER + "\n\n" + body
    return dict(subject=f"Documents still needed for {PERIOD_WORD[client_type]}", body=body, items=[r["rule"] for r in items])

# ---- approval state machine: draft -> approved -> (outbox) ; draft -> rejected ----
@dataclass
class Chase:
    client_id: str; subject: str; body: str; items: list
    status: str = "draft"; approved_by: str | None = None; approved_at: str | None = None
    reminders: list = field(default_factory=list); audit: list = field(default_factory=list)
    def log(self, actor, action, **kw): self.audit.append(dict(ts=dt.datetime.now().isoformat(timespec="seconds"), actor=actor, action=action, **kw))

def create(client_id, d, actor="system"):
    c = Chase(client_id, d["subject"], d["body"], d["items"]); c.log(actor, "draft_created", items=d["items"]); return c

def approve(c, user, now=None):
    """Human gate. Only a named person can approve. Produces an outbox entry; it does NOT send."""
    assert c.status == "draft", f"cannot approve from {c.status}"
    if not user or user in ("system", "llm"): raise PermissionError("approval requires a named human")
    now = now or dt.datetime.now(); c.status, c.approved_by, c.approved_at = "approved", user, now.isoformat(timespec="seconds")
    c.reminders = schedule(now); c.log(f"user:{user}", "approved"); return dict(to=c.client_id, subject=c.subject, body=c.body, state="READY_FOR_HUMAN_SEND")

def reject(c, user, reason=""):
    assert c.status == "draft"; c.status = "rejected"; c.log(f"user:{user}", "rejected", reason=reason)

# ---- reminders: day 3 / 7 / 14 after approval, each re-checked against what is STILL missing ----
CADENCE_DAYS = (3, 7, 14)
def schedule(approved_at):
    return [dict(day=d, due=(approved_at + dt.timedelta(days=d)).date().isoformat(), state="pending") for d in CADENCE_DAYS]

def due_reminders(c, today, current_results):
    """Reminders due today or earlier. Drops items that have since arrived; cancels all if nothing is missing."""
    still = missing_items(current_results)
    if not still:
        for r in c.reminders: r["state"] = "cancelled_resolved"
        c.log("system", "resolved"); return []
    out = []
    for r in c.reminders:
        if r["state"] == "pending" and r["due"] <= today.isoformat():
            r["state"] = "draft_needed"; out.append(dict(day=r["day"], items=[x["rule"] for x in still]))
    return out
