"""The checklist decision engine (M5). Pure and deterministic: the same inputs always give the same result, and nothing here reads a clock,
a file, a database or a model.

Inputs: a validated template, the job's explicit period, the client's names, the job's answered facts, every document received for the job (with
its intake and extraction state), the evidence links and decisions people recorded, and whether the practice allows automatic acceptance.
Output: for every item a state, the reasons, the evidence that supports it, the gaps, and a plain-English explanation.

Safety rules this module exists to keep (each has a property test):
  - Receipt is not acceptance. A document counts toward an item only if a person accepted it for that item, or the practice switched on automatic
    acceptance AND the document passed every check (right type, every needed value checked against the document, the client's name, inside the
    period). Nothing else completes an item.
  - A duplicate, out-of-period, wrong-client, unread or rejected document never completes an item.
  - Unknown stays unclear: an unanswered question, an ambiguous date that falls on both sides of a boundary, a statement with no stated period,
    a period whose shape does not fit the template, documents still being read. Unclear is never complete.
  - A set ("all sales invoices") is never complete from a count; a practitioner confirms the set (decision 3).
  - Decisions and links count only for the exact item definition they were made on (decision 9).
States: complete, missing, unclear, not_applicable, waived."""
import dataclasses, datetime as dt
from decimal import Decimal
from . import names, periods
from .periods import Range
from .template import Template

STATES = ("complete", "missing", "unclear", "not_applicable", "waived")
OK_FIELD = ("verified", "confirmed", "corrected")          # a value checked against the document, or set by a person
UNREAD_UPLOAD = ("quarantined",)
UNREADABLE_UPLOAD = ("needs_attention",)
UNREADABLE_EXTRACTION = ("failed_recoverable",)
IGNORED_UPLOAD = ("rejected", "duplicate")
READ_EXTRACTION = ("extracted", "needs_review", "reviewed")
DECISIONS = ("not_applicable", "waive", "confirm_set_complete", "reopen")
ENGINE_FACTS = ("nonstandard_period_reason",)               # facts the engine itself understands, beyond a template's questions
ENGINE_VERSION = "m5.1"
PRACTICE_SOURCE = {"id": "practice", "title": "Added for this job by the practice", "url": None, "supports": "a request the practice made for this job"}
LIMIT_NOTE = ("Completeness covers only the items requested here and the days a statement covers. It cannot tell whether every invoice "
              "the business issued or received was sent: a practitioner confirms each set.")


@dataclasses.dataclass(frozen=True)
class Field:
    status: str                                    # verified | needs_review | absent | confirmed | corrected
    date: dt.date | None = None
    alternatives: tuple = ()                       # other valid readings of a date (ambiguous dd/mm), as dates
    amount: Decimal | None = None
    currency: str | None = None
    text: str | None = None


@dataclasses.dataclass(frozen=True)
class Document:
    id: str
    filename: str
    upload_state: str                              # quarantined | clean | rejected | duplicate | needs_attention
    extraction_state: str | None = None            # None (not started) | pending | extracted | needs_review | failed_recoverable | reviewed
    doc_type: str | None = None
    fields: dict = dataclasses.field(default_factory=dict)
    vat_number_present: bool | None = None
    duplicate_of: str | None = None


@dataclasses.dataclass(frozen=True)
class Link:
    item: str                                      # item key (a coverage item's account form: 'bank_statements@main')
    document: str
    action: str                                    # accept | reject
    item_sha: str
    reason: str = ""
    actor: str = ""
    seq: int = 0                                   # order of recording; the latest per (item, document) wins


@dataclasses.dataclass(frozen=True)
class Decision:
    item: str
    action: str                                    # not_applicable | waive | confirm_set_complete | reopen
    item_sha: str
    reason: str = ""
    actor: str = ""
    seq: int = 0


@dataclasses.dataclass(frozen=True)
class Job:
    period: Range
    client_names: tuple                            # the client's name and its admin-entered aliases
    facts: dict = dataclasses.field(default_factory=dict)
    documents: tuple = ()
    links: tuple = ()
    decisions: tuple = ()
    auto_accept: bool = False
    manual_items: tuple = ()                       # extra items the practice added for this job: dicts {key, label, request, severity}


def manual_item(m: dict) -> dict:
    """The item definition of a practice's manual item (its hash is what links and decisions bind to)."""
    return {"key": m["key"], "label": m["label"], "kind": "reviewer_assigned", "source": "practice", "severity": m.get("severity", "blocker"),
            "request": m["request"], "evidence_hint": "a document the practice asked for; a reviewer links it"}


def long_date(d: dt.date) -> str: return f"{d.day} {d.strftime('%B')} {d.year}"


def range_text(r: Range) -> str: return long_date(r.start) if r.start == r.end else f"{long_date(r.start)} to {long_date(r.end)}"


def slug(s: str) -> str:
    out = "".join(c if c.isalnum() else "_" for c in names.tidy(s)).strip("_")
    while "__" in out: out = out.replace("__", "_")
    return out[:40] or "account"


# ---------------------------------------------------------------- one document against one item
def readings(f: Field | None) -> list[dt.date]:
    if f is None or f.date is None: return []
    if f.status in ("confirmed", "corrected"): return [f.date]          # a person settled it
    return [f.date, *f.alternatives]


def assess(doc: Document, item: dict, job: Job) -> dict:
    """What this document can do for this item WITHOUT a person: its problems (empty = it passed every automatic check) and its coverage."""
    probs, cover = [], None
    fs = doc.fields
    if doc.extraction_state not in READ_EXTRACTION: return {"problems": ["not_read"], "coverage": None}
    party, dated = item["party"], item["dated"]
    if party == "addressed_to":
        f = fs.get("addressed_to")
        if f is None or f.status == "absent" or not f.text: probs.append("addressee_not_shown")
        elif f.status not in OK_FIELD: probs.append("addressee_not_checked")
        elif not names.matches(f.text, job.client_names): probs.append("possible_wrong_client")
    else:
        probs.append("client_not_checkable")                            # the issuer is not extracted, or the type names no party: a person confirms
    if dated == "in_period":
        f = fs.get("document_date")
        where = periods.placement(readings(f), job.period)
        if where == "unknown": probs.append("no_date")
        elif where == "outside": probs.append("outside_period")
        elif where == "straddles": probs.append("date_ambiguous_across_period_boundary")
        elif f.status not in OK_FIELD: probs.append("date_not_checked")
    elif dated == "coverage":
        s, e = fs.get("period_start"), fs.get("period_end")
        rs, re_ = readings(s), readings(e)
        if not rs or not re_: probs.append("no_statement_period")
        elif len(rs) > 1 or len(re_) > 1: probs.append("statement_period_ambiguous")
        elif re_[0] < rs[0]: probs.append("statement_period_reversed")
        else:
            cover = periods.clip(Range(rs[0], re_[0]), job.period)
            if cover is None: probs.append("outside_period")
            elif s.status not in OK_FIELD or e.status not in OK_FIELD: probs.append("statement_period_not_checked")
    else:
        probs.append("period_not_checkable")
    return {"problems": probs, "coverage": cover}


def statement_range(doc: Document, job: Job) -> Range | None:
    """The part of the job period a statement covers, by its recorded period (used for a statement a PERSON accepted)."""
    s, e = doc.fields.get("period_start"), doc.fields.get("period_end")
    if not s or not e or s.date is None or e.date is None or e.date < s.date: return None
    return periods.clip(Range(s.date, e.date), job.period)


# ---------------------------------------------------------------- the checklist
def evaluate(t: Template, job: Job) -> dict:
    facts = dict(job.facts)
    docs = sorted(job.documents, key=lambda d: d.id)
    unreadable = [d for d in docs if d.upload_state in UNREADABLE_UPLOAD or (d.upload_state == "clean" and d.extraction_state in UNREADABLE_EXTRACTION)]
    unread = [d for d in docs if d not in unreadable and (d.upload_state in UNREAD_UPLOAD or (d.upload_state == "clean" and d.extraction_state not in READ_EXTRACTION))]
    ignored = [d for d in docs if d.upload_state in IGNORED_UPLOAD]
    read = [d for d in docs if d.upload_state == "clean" and d.extraction_state in READ_EXTRACTION]
    by_id = {d.id: d for d in docs}
    shape = periods.period_problems(t.content["period_kind"], job.period)
    shape_ok = not shape or (t.content["period_kind"] == "vat_quarter" and bool(str(facts.get("nonstandard_period_reason") or "").strip()))
    latest_link, latest_dec = {}, {}
    for l in sorted(job.links, key=lambda l: l.seq): latest_link[(l.item, l.document)] = l
    for d in sorted(job.decisions, key=lambda d: d.seq): latest_dec[d.item] = d
    # a document a person has already decided about (accepted or rejected for any item, on that item's CURRENT definition) is no longer waiting
    # to be read: the person read it. A link made on an older definition of an item counts for nothing, here as everywhere (decision 9).
    from .template import sha256 as _sha0
    current = {i["key"]: _sha0(i) for i in t.items}
    current.update({m["key"]: _sha0(manual_item(m)) for m in job.manual_items})
    handled = {dk for (ik, dk), l in latest_link.items() if current.get(ik.split("@")[0]) == l.item_sha}
    all_unread, all_unreadable = unread, unreadable
    unread = [d for d in unread if d.id not in handled]
    unreadable = [d for d in unreadable if d.id not in handled]
    notices, out = [], []

    for it in [*t.items, *(manual_item(m) for m in job.manual_items)]:
        sha = _sha0(it)
        units = [(it["key"], None)]
        accounts = None
        if it["kind"] == "coverage":
            accounts = facts.get("bank_accounts")
            if isinstance(accounts, list) and accounts:
                units = [(f"{it['key']}@{slug(a)}", a) for a in accounts]
        for key, account in units:
            r = item_result(t, it, sha, key, account, accounts, job, facts, read, unread, unreadable, by_id, latest_link, latest_dec, notices)
            if not shape_ok and r["state"] in ("complete", "missing", "unclear"):
                r["reasons"] = [*r["reasons"], *(f"period_shape:{c}" for c in shape)]
                if r["state"] == "complete": r["state"] = "unclear"
            r["explanation"] = explain(r, job)
            out.append(r)

    for (ik, dk), l in latest_link.items():
        if not any(o["key"] == ik for o in out): notices.append({"code": "link_for_unknown_item", "item": ik, "document": dk})
    for ik, d in latest_dec.items():
        if not any(o["key"] == ik for o in out): notices.append({"code": "decision_for_unknown_item", "item": ik})
    counts = {s: sum(o["state"] == s for o in out) for s in STATES}
    return {
        "template": {"key": t.key, "sha256": t.sha256, "title": t.content["title"], "supported_for_pilot": t.content["supported_for_pilot"],
                     "practitioner_reviewed": t.content["practitioner_reviewed"], "notice": t.content["notice"]},
        "period": {**job.period.iso(), "kind": t.content["period_kind"], "shape_problems": shape, "shape_accepted": shape_ok,
                   "text": range_text(job.period)},
        "summary": counts, "items": out,
        "documents": {"received": len(docs), "read": len(read), "still_being_read": [d.id for d in all_unread], "could_not_be_read": [d.id for d in all_unreadable],
                      "decided_by_a_person_while_unread": sorted(d.id for d in all_unread + all_unreadable if d.id in handled),
                      "not_counted": [{"id": d.id, "filename": d.filename, "why": d.upload_state, "duplicate_of": d.duplicate_of} for d in ignored]},
        "questions": [{"fact": f["key"], "question": f["question"], "type": f["type"], **({"options": f["options"]} if "options" in f else {})}
                      for f in t.content["facts"] if f["key"] not in facts],
        "notices": sorted(notices, key=lambda n: (n["code"], n.get("item", ""), n.get("document", ""))),
        "limits": LIMIT_NOTE,
    }


def item_result(t, it, sha, key, account, accounts, job, facts, read, unread, unreadable, by_id, latest_link, latest_dec, notices):
    kind = it["kind"]
    base = {"key": key, "item": it["key"], "label": it["label"] + (f" ({account})" if account else ""), "kind": kind, "severity": it["severity"],
            "source": PRACTICE_SOURCE if it["source"] == "practice" else t.sources[it["source"]], "account": account, "item_sha256": sha, "reasons": [], "evidence": [], "candidates": [],
            "gaps": [], "flags": [], "decision": None, "question": None}
    # applicability
    w = it.get("when")
    if w:
        v = facts.get(w["fact"])
        if v is None:
            q = t.facts[w["fact"]]
            return {**base, "state": "unclear", "reasons": [f"question_unanswered:{w['fact']}"], "question": {"fact": w["fact"], "question": q["question"]}}
        if v not in w.get("in", [w.get("equals")]):
            return {**base, "state": "not_applicable", "reasons": [f"does_not_apply:{w['fact']}"]}
    # decisions: only those made on this exact item definition count
    d = latest_dec.get(key)
    if d and d.item_sha != sha:
        notices.append({"code": "decision_from_other_item_version_not_applied", "item": key, "action": d.action})
        d = None
    if d and d.action == "reopen": d = None
    if d and d.action in ("not_applicable", "waive"):
        return {**base, "state": "not_applicable" if d.action == "not_applicable" else "waived", "reasons": [f"decided:{d.action}"],
                "decision": {"action": d.action, "reason": d.reason, "actor": d.actor}}
    if d and (d.action != "confirm_set_complete" or kind != "collection"):
        notices.append({"code": "decision_not_valid_for_item", "item": key, "action": d.action}); d = None

    accepted, candidates, rejected, flags_despite = [], [], [], []
    for (ik, did), l in latest_link.items():
        if ik != key or did not in by_id: continue
        if l.item_sha != sha:
            notices.append({"code": "link_from_other_item_version_not_applied", "item": key, "document": did}); continue
        doc = by_id[did]
        if doc.upload_state in IGNORED_UPLOAD:
            notices.append({"code": "link_to_document_not_counted", "item": key, "document": did}); continue
        if l.action == "reject": rejected.append(did); continue
        if doc.upload_state != "clean":
            notices.append({"code": "link_to_document_not_released", "item": key, "document": did}); continue
        # a person's acceptance is the person's decision; what the automatic check would have said is kept visible beside it
        despite = [x for x in assess(doc, it, job)["problems"] if x not in ("client_not_checkable", "period_not_checkable", "awaiting_review")] if kind != "reviewer_assigned" else []
        if despite: flags_despite.append({"code": "accepted_by_a_person_despite", "document": did, "filename": doc.filename, "problems": despite})
        accepted.append({"document": did, "filename": doc.filename, "by": "person", "actor": l.actor, "reason": l.reason,
                         "coverage": statement_range(doc, job).iso() if kind == "coverage" and statement_range(doc, job) else None,
                         "_range": statement_range(doc, job) if kind == "coverage" else None, "_doc": doc})
    linked = {a["document"] for a in accepted} | set(rejected)
    multi_account = kind == "coverage" and isinstance(accounts, list) and len(accounts) > 1
    if multi_account:   # a statement a person assigned to another account of this item is that account's, not a candidate here
        linked |= {dk for (ik, dk), l in latest_link.items() if ik != key and ik.split("@")[0] == it["key"] and l.action == "accept" and l.item_sha == sha}
    if kind != "reviewer_assigned":
        for doc in read:
            if doc.id in linked or doc.doc_type not in it["doc_types"]: continue
            a = assess(doc, it, job)
            probs = list(a["problems"])
            if multi_account: probs.append("statement_needs_account")
            entry = {"document": doc.id, "filename": doc.filename, "problems": probs,
                     "coverage": a["coverage"].iso() if a["coverage"] else None}
            if not probs and job.auto_accept:
                accepted.append({"document": doc.id, "filename": doc.filename, "by": "practice_policy", "actor": "", "reason": "passed every automatic check",
                                 "coverage": entry["coverage"], "_range": a["coverage"], "_doc": doc})
            else:
                if not probs: entry["problems"] = ["awaiting_review"]
                candidates.append(entry)
    # duplicates and rejected files are never evidence (listed once at checklist level); out-of-period documents are not evidence of anything
    out_period = [c for c in candidates if "outside_period" in c["problems"]]
    in_play = [c for c in candidates if "outside_period" not in c["problems"]]
    waiting = []
    if unread: waiting.append("documents_still_being_read")
    if unreadable: waiting.append("documents_could_not_be_read")
    state, reasons, gaps, unfilled = "missing", [], [], []
    if kind == "coverage":
        covered = [a["_range"] for a in accepted if a["_range"]]
        for a in accepted:
            if a["_range"] is None: reasons.append("accepted_statement_has_no_period")
        gaps = periods.gaps(job.period, covered)
        if not gaps:
            state = "complete"
            if accounts is None: state, reasons = "unclear", [*reasons, "accounts_not_confirmed"]
        else:
            # days that NOTHING received covers (not even a statement waiting for review) are missing: chase those; if every gap could be
            # filled by something waiting, a person decides first. A waiting statement with no readable period could cover anything.
            maybe = [Range(dt.date.fromisoformat(c["coverage"]["start"]), dt.date.fromisoformat(c["coverage"]["end"])) for c in in_play if c["coverage"]]
            unknown_reach = any(not c["coverage"] for c in in_play)
            unfilled = [] if unknown_reach else periods.gaps(job.period, covered + maybe)
            state = "missing" if unfilled and not waiting else "unclear"
            if in_play: reasons.append("statements_awaiting_review")
            reasons += waiting
            if not accepted and not in_play: reasons.append("only_outside_period" if out_period else "none_received")
            elif state == "missing": reasons.append("partial_coverage")
    elif kind == "collection":
        if accepted and d and d.action == "confirm_set_complete":
            state = "complete"
        elif accepted or in_play or waiting:
            state = "unclear"
            if accepted: reasons.append("awaiting_set_confirmation")
            if in_play: reasons.append("documents_awaiting_review")
            reasons += waiting
        else:
            reasons.append("only_outside_period" if out_period else "none_received")
        if d and d.action == "confirm_set_complete" and not accepted:
            notices.append({"code": "set_confirmed_with_no_accepted_document", "item": key})
    else:   # single, reviewer_assigned
        if accepted: state = "complete"
        elif in_play or waiting:
            state = "unclear"
            if in_play: reasons.append("documents_awaiting_review")
            reasons += waiting
        else:
            reasons.append("only_outside_period" if out_period else "none_received")
    flags = list(flags_despite)
    if "vat_number_visible" in it.get("flags", []):
        for a in accepted:
            v = a["_doc"].vat_number_present
            if v is not True: flags.append({"code": "no_vat_number_visible" if v is False else "vat_number_unclear", "document": a["document"], "filename": a["filename"]})
    ev = [{k: v for k, v in a.items() if not k.startswith("_")} for a in sorted(accepted, key=lambda a: a["document"])]
    dec = {"action": d.action, "reason": d.reason, "actor": d.actor} if d else None
    return {**base, "state": state, "reasons": reasons, "evidence": ev, "candidates": sorted(in_play + out_period, key=lambda c: c["document"]),
            "rejected": sorted(rejected), "gaps": [g.iso() for g in gaps], "gap_months": periods.months_touched(gaps),
            "nothing_received_for": [g.iso() for g in unfilled], "flags": flags, "decision": dec,
            "request": request_text(it, job, account, unfilled if state == "missing" else gaps)}


def request_text(it: dict, job: Job, account, gaps) -> str:
    """The item's request, filled from structured facts only (for M6 drafts). Never free text from a document."""
    g = "; ".join(range_text(x) for x in gaps) if gaps else range_text(job.period)
    return (it["request"].replace("{period_start}", long_date(job.period.start)).replace("{period_end}", long_date(job.period.end))
            .replace("{account}", account or "each business bank account").replace("{gaps}", g))


REASON_TEXT = {
    "none_received": "Nothing has been received for this yet.",
    "only_outside_period": "The only documents received for this are dated outside the period, so they do not count.",
    "partial_coverage": "The statements accepted so far do not cover every day of the period.",
    "documents_still_being_read": "Some documents are still being checked or read; one of them may be for this.",
    "documents_could_not_be_read": "A document could not be read automatically; a person needs to look at it, and it may be for this.",
    "documents_awaiting_review": "A document that may be for this is waiting for a person to check it.",
    "statements_awaiting_review": "A statement that may fill the gap is waiting for a person to check it.",
    "awaiting_set_confirmation": "Documents have been accepted, but a practitioner has not yet confirmed the set is complete. The tool cannot tell whether every one was sent.",
    "accounts_not_confirmed": "The statements cover the whole period, but nobody has confirmed which bank accounts the business used.",
    "accepted_statement_has_no_period": "An accepted statement has no recorded period, so the days it covers are not counted.",
}
PROBLEM_TEXT = {
    "awaiting_review": "passed every automatic check; the practice accepts documents only after a person reviews them",
    "possible_wrong_client": "addressed to a name that is not this client's",
    "addressee_not_shown": "no addressee could be read",
    "addressee_not_checked": "the addressee could not be checked against the document",
    "client_not_checkable": "who issued it cannot be read automatically; a person confirms it is the client's",
    "no_date": "no date could be read",
    "outside_period": "dated outside the period",
    "date_ambiguous_across_period_boundary": "the date can be read two ways, one inside the period and one outside",
    "date_not_checked": "the date could not be checked against the document",
    "no_statement_period": "the statement does not show the period it covers",
    "statement_period_ambiguous": "the statement's dates can be read more than one way",
    "statement_period_reversed": "the statement's end date is before its start date",
    "statement_period_not_checked": "the statement's dates could not be checked against the document",
    "statement_needs_account": "the business has more than one bank account, so a person says which account this statement is for",
    "period_not_checkable": "whether it belongs to this period cannot be read automatically; a person confirms it",
    "not_read": "it has not been read yet",
}


def explain(r: dict, job: Job) -> str:
    s = r["state"]
    if s == "not_applicable" and r["decision"]: return f"Marked not applicable by a person: {r['decision']['reason']}"
    if s == "not_applicable": return f"Does not apply to this client (answer to: {r['reasons'][0].split(':', 1)[1].replace('_', ' ')})."
    if s == "waived": return f"Waived by a person: {r['decision']['reason']}"
    parts = []
    if r["question"]: parts.append(f"Needs an answer first: {r['question']['question']}")
    if s == "complete":
        files = ", ".join(e["filename"] for e in r["evidence"])
        who = "a person" if all(e["by"] == "person" for e in r["evidence"]) else "a person or the practice's automatic check"
        parts.append(f"Complete. Accepted by {who}: {files}." + (" The set was confirmed complete by a practitioner." if r["decision"] else ""))
    elif r["evidence"]:
        parts.append("Accepted so far: " + ", ".join(e["filename"] for e in r["evidence"]) + ".")
    if r["gaps"]:
        parts.append("Not covered: " + "; ".join(range_text(Range(dt.date.fromisoformat(g["start"]), dt.date.fromisoformat(g["end"]))) for g in r["gaps"]) + ".")
    for c in r["reasons"]:
        if c in REASON_TEXT: parts.append(REASON_TEXT[c])
        elif c.startswith("period_shape:"): parts.append("The job's dates do not fit this kind of period, so nothing is treated as complete until they are corrected or a reason is recorded.")
    for c in r["candidates"]:
        parts.append(f"{c['filename']}: " + "; ".join(PROBLEM_TEXT.get(p, p.replace('_', ' ')) for p in c["problems"]) + ".")
    for f in r["flags"]:
        if f["code"] == "no_vat_number_visible": parts.append(f"For information: {f['filename']} shows no VAT number.")
        elif f["code"] == "vat_number_unclear": parts.append(f"For information: whether {f['filename']} shows a VAT number could not be read.")
        else: parts.append(f"{f['filename']} was accepted by a person although " + "; ".join(PROBLEM_TEXT.get(x, x) for x in f["problems"]) + ".")
    return " ".join(parts)
