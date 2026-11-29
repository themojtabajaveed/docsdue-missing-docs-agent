"""The review queue (M9): pure functions that turn what the API already knows about a job (its computed checklist, its latest draft and hand-off
state, its delivery flag) into a lane, a severity rank and a one-line exception for the split-triage screen. No database, no writes.

Lanes (first rule that matches): not_delivered > needs_decision > ready_to_send > waiting_on_client. Two groups sit outside the lanes:
being_read (documents still being checked; nothing to decide yet) and complete (nothing missing or unclear). The VAT due date is DERIVED for
display only: the usual HMRC deadline for an online VAT return is one calendar month and seven days after the end of the period
(https://www.gov.uk/vat-returns/deadlines). It is never stored and it is not tax advice."""
import calendar, datetime as dt

LANES = ("not_delivered", "needs_decision", "ready_to_send", "waiting_on_client")
GROUPS = LANES + ("being_read", "complete")

# severity order: lower is more urgent (section 1 of docs/milestones/M9_PLAN.md)
SEVERITY = {"not_delivered": 0, "unreadable_document": 1, "needs_review": 1, "no_checklist": 1, "wrong_period": 2, "wrong_client": 2, "question": 3,
            "missing": 4, "approval_stale": 5, "awaiting_approval": 5, "ready_to_send": 6, "reported_not_sent": 6, "waiting_on_client": 7,
            "being_read": 8, "complete": 9}
TONE = {"not_delivered": "red", "needs_decision": "amber", "ready_to_send": "neutral", "waiting_on_client": "neutral", "being_read": "neutral", "complete": "green"}
PERSON_REASONS = {"statements_awaiting_review", "documents_awaiting_review", "awaiting_set_confirmation", "accounts_not_confirmed", "accepted_statement_has_no_period"}
PROBLEM_CODE = {"outside_period": "wrong_period", "possible_wrong_client": "wrong_client"}
CHIP = {"not_delivered": "Not delivered", "unreadable_document": "Unreadable document", "needs_review": "Needs review", "no_checklist": "No checklist",
        "wrong_period": "Wrong period", "wrong_client": "Wrong client", "question": "Question to answer", "approval_stale": "Approval no longer valid",
        "awaiting_approval": "Awaiting approval", "ready_to_send": "Ready to send", "reported_not_sent": "Reported not sent",
        "waiting_on_client": "Waiting on client", "being_read": "Being read", "complete": "Complete"}


def vat_due(period_end: dt.date) -> dt.date:
    """One calendar month and seven days after the end of the period: a period ending on a month end runs to the end of the next month."""
    y, m = (period_end.year + (period_end.month == 12), period_end.month % 12 + 1)
    last_next = calendar.monthrange(y, m)[1]
    month_end = period_end.day == calendar.monthrange(period_end.year, period_end.month)[1]
    base = dt.date(y, m, last_next if month_end else min(period_end.day, last_next))
    return base + dt.timedelta(days=7)


def missing_chip(item: dict) -> str:
    label = (item.get("label") or "").lower()
    if item.get("kind") == "coverage" or "statement" in label: return "Missing statement"
    if "invoice" in label: return "Missing invoices"
    if "note" in label: return "Missing notes"
    return "Missing document"


def _exception(code, item=None, document=None, chip=None):
    return {"code": code, "chip": chip or CHIP[code], "item": item, "document": document, "severity": SEVERITY[code]}


def classify(checklist: dict | None, draft: dict | None, delivery: dict | None) -> dict:
    """checklist = the engine's evaluate() result (or None without a template); draft = {"status", "handoff": {"outcome", "system_send"}} for the
    latest draft version (or None); delivery = the M8 job_delivery() result. Returns {lane, group, tone, exception}."""
    def out(group, exc):
        lane = group if group in LANES else None
        return {"lane": lane, "group": group, "tone": TONE[group], "exception": exc}

    if delivery and delivery.get("not_delivered"): return out("not_delivered", _exception("not_delivered"))
    if checklist is None: return out("needs_decision", _exception("no_checklist"))
    items, docs = checklist["items"], checklist["documents"]
    if docs.get("could_not_be_read"): return out("needs_decision", _exception("unreadable_document", document=docs["could_not_be_read"][0]))
    # any document the agent flagged against an item needs a person: the most specific problem wins
    flagged = []
    for it in items:
        for c in it.get("candidates") or []:
            codes = [PROBLEM_CODE[p] for p in c["problems"] if p in PROBLEM_CODE]
            flagged.append((0 if codes else 1, codes[0] if codes else "needs_review", it, c))      # a named problem beats a plain "check this"
    # ties: the item key, then the file name (the same on every run of the same data), then the document id
    if flagged:
        _, code, it, c = sorted(flagged, key=lambda f: (f[0], SEVERITY[f[1]], f[2]["key"], f[3]["filename"] or "", f[3]["document"]))[0]
        return out("needs_decision", _exception(code, item=it["key"], document=c["document"]))
    unclear = [it for it in items if it["state"] == "unclear"]
    # an item that is unclear only because a document is still being read waits for the reader, not for a person
    reading = lambda it: "documents_still_being_read" in (it.get("reasons") or []) and not set(it.get("reasons") or []) & PERSON_REASONS
    plain = [it for it in unclear if not it.get("question") and not reading(it)]
    if plain: return out("needs_decision", _exception("needs_review", item=plain[0]["key"]))
    asked = [it for it in unclear if it.get("question")]
    if asked: return out("needs_decision", _exception("question", item=asked[0]["key"]))
    if checklist.get("questions"): return out("needs_decision", _exception("question"))
    missing = [it for it in items if it["state"] == "missing"]
    status = draft and draft.get("status")
    handoff = (draft or {}).get("handoff") or {}
    outcome, system_send = handoff.get("outcome"), handoff.get("system_send")
    if missing:
        if status == "approval_stale": return out("needs_decision", _exception("approval_stale", item=missing[0]["key"]))
        if status == "awaiting_approval": return out("needs_decision", _exception("awaiting_approval", item=missing[0]["key"]))
        if status == "approved":
            if outcome in ("handed_off", "sent_unchanged", "sent_changed") or system_send:
                return out("waiting_on_client", _exception("waiting_on_client", item=missing[0]["key"]))
            if outcome == "not_sent": return out("ready_to_send", _exception("reported_not_sent", item=missing[0]["key"]))
            return out("ready_to_send", _exception("ready_to_send", item=missing[0]["key"]))
        if docs.get("still_being_read"): return out("being_read", _exception("being_read"))
        return out("needs_decision", _exception("missing", item=missing[0]["key"], chip=missing_chip(missing[0])))
    if docs.get("still_being_read"): return out("being_read", _exception("being_read"))
    return out("complete", _exception("complete"))


# Age is how long the job has been in its CURRENT state, counted from the event that put it there (not from the latest activity of any kind, so
# answering an unrelated question or reading a document does not make an old problem look new). Each exception names its starting event.
AGE_BASIS = {
    "not_delivered": ("last_report", "since the bounce was reported"),
    "unreadable_document": ("document", "since the document arrived"),
    "needs_review": ("document", "since the document arrived"),
    "wrong_period": ("document", "since the document arrived"),
    "wrong_client": ("document", "since the document arrived"),
    "no_checklist": ("job_created", "since the job was opened"),
    "question": ("job_created", "since the job was opened"),
    "missing": ("job_created", "since the job was opened"),
    "awaiting_approval": ("draft_created", "since this draft was made"),
    "approval_stale": ("last_activity", "since the change that made the approval stale"),
    "ready_to_send": ("approved", "since it was approved"),
    "reported_not_sent": ("last_report", "since it was reported not sent"),
    "waiting_on_client": ("first_opened", "since the chase was first opened"),
    "being_read": ("latest_upload", "since the latest document arrived"),
    "complete": ("last_activity", "since the last change"),
}


def age(code: str, events: dict, now):
    """(days, since, basis) for an exception code. `events` maps event names to timestamps; a missing event falls back to the latest activity,
    and a job never has a negative age."""
    event, text = AGE_BASIS[code]
    since = events.get(event)
    if since is None: since, text = events.get("last_activity"), "since the last change"
    if since is None: return None, None, None
    return max(0, (now - since).days), since, text


def initials(name: str | None) -> str:
    words = [w for w in (name or "").replace("(SYNTHETIC)", "").split() if w[:1].isalpha()]
    return "".join(w[0].upper() for w in words[:2]) or "—"


def sort_key(row: dict):
    """Severity, then due date (none last), then age (oldest first), then client name."""
    due = row.get("due_date") or "9999-12-31"
    return (row["exception"]["severity"], due, -(row.get("age_days") or 0), row["client"].lower(), row["id"])
