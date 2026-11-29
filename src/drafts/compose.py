"""Chase drafts (M6): the text is built ONLY from structured facts (the checklist's missing items, each with the request the engine built from the
template and the job's dates; the client's name; the practice's name). No model writes or rewrites it, and nothing a client sent is quoted, so a
document cannot inject an instruction, a recipient or an obligation into a draft. Pure functions, no I/O."""
import hashlib

FOOTER = "You can send them through the secure upload link we gave you, or reply to let us know if anything does not apply."


def requested(checklist: dict) -> list[dict]:
    """The items a draft asks for: exactly those the checklist calls missing, in checklist order. Unclear items are a person's job, not a chase."""
    return [{"key": i["key"], "label": i["label"], "request": i["request"], "severity": i["severity"]} for i in checklist["items"] if i["state"] == "missing"]


def compose(checklist: dict, client_name: str, practice_name: str, recipient: str) -> dict:
    items = requested(checklist)
    if not items: raise ValueError("nothing_to_request")
    period = checklist["period"]["text"]
    lines = [f"Hello {client_name},", "", f"To finish our work for {period}, we still need:", ""]
    lines += [f"- {it['request'][0].upper() + it['request'][1:]}" for it in items]
    lines += ["", FOOTER, "", "Thank you,", practice_name]
    return {"recipient": recipient, "subject": f"Documents still needed for {period}", "body": "\n".join(lines), "items": items}


def message_sha256(recipient: str, subject: str, body: str) -> str:
    """The same hash the database computes (migration 0009): exactly what would be sent."""
    return hashlib.sha256(f"{recipient}\n{subject}\n{body}".encode("utf-8")).hexdigest()


def staleness(draft: dict, latest_version: int, decision: dict | None, checklist_version: str, contact_email: str | None, approver_role: str | None,
              four_eyes_since=None) -> list[str]:
    """Every reason an approval can no longer be used (empty = valid). Invariant 3: any edit, document arrival, contact change or rule change, or the
    approver losing their role, makes an approval stale. R44: once the practice has switched four-eyes on (four_eyes_since = when it last did), an
    approval its author gave before then is stale for good, even if four-eyes is later switched off again."""
    out = []
    if decision is None or decision["action"] != "approve": return ["not_approved"]
    if draft["version"] != latest_version: out.append("a_newer_draft_version_exists")
    if decision["checklist_version"] != checklist_version: out.append("the_checklist_changed_since_approval")
    if contact_email is None or decision["recipient"] != contact_email: out.append("the_client_contact_address_changed")
    if decision["message_sha256"] != message_sha256(draft["recipient"], draft["subject"], draft["body"]): out.append("the_message_differs_from_what_was_approved")
    if approver_role not in ("admin", "reviewer"): out.append("the_approver_is_no_longer_a_reviewer_or_admin")
    if four_eyes_since is not None and decision.get("created_by") is not None and str(decision.get("created_by")) == str(draft.get("created_by")) \
            and decision.get("created_at") is not None and decision["created_at"] < four_eyes_since:
        out.append("four_eyes_now_required")
    return out


STALE_TEXT = {
    "not_approved": "Not approved yet.",
    "a_newer_draft_version_exists": "The draft was edited after this approval.",
    "the_checklist_changed_since_approval": "The checklist changed after approval (a document arrived, a decision was recorded or a rule changed). Check the outstanding items again.",
    "the_client_contact_address_changed": "The client's contact address changed after approval.",
    "the_message_differs_from_what_was_approved": "The message is not the one that was approved.",
    "the_approver_is_no_longer_a_reviewer_or_admin": "The person who approved it no longer has a reviewer or admin role.",
    "four_eyes_now_required": "The practice now requires a second person to approve: the author of this draft approved it. Ask a colleague to approve a new version.",
}


def export_text(draft: dict, decision: dict, approver: str) -> str:
    return (f"To: {draft['recipient']}\nSubject: {draft['subject']}\n\n{draft['body']}\n\n"
            f"-----\nNOT SENT. Approved for manual sending by {approver} at {decision['created_at']} (draft version {draft['version']}, message sha256 "
            f"{decision['message_sha256']}, checklist version {decision['checklist_version'][:16]}). Copy it into your own email account to send it.\n")
