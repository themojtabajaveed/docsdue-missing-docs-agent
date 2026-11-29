"""What staff (and, in M3b, the client's upload page) are told about an upload. Every state and reason has a plain-English sentence; nothing in it
comes from the file itself."""
from .formats import REASONS

STATE = {
    "quarantined": "Received. The file is being checked and can be opened once the checks pass.",
    "clean": "Checked and accepted.",
    "duplicate": "This exact file was already received for this practice; the earlier copy is used.",
}
ATTENTION = {
    "scan_unavailable": "Received and held safely, but the malware scanner was unavailable. It will be checked once the scanner is back.",
    "sandbox_unavailable": "Received and held safely, but the file checker was unavailable. It will be checked once it is back.",
    "worker_crashed": "Received and held safely, but checking it failed repeatedly. Someone at the practice will look at it.",
    "quarantine_missing": "Received, but the stored copy is missing. Please send the file again.",
    "quarantine_corrupt": "Received, but the stored copy is damaged. Please send the file again.",
}
GENERIC_ATTENTION = "Received and held safely, but the checks could not be completed. Someone at the practice will look at it."


def message(state: str, reason: str | None) -> str:
    if state == "rejected": return REASONS.get(reason, "This file could not be accepted.")
    if state == "needs_attention": return ATTENTION.get(reason, GENERIC_ATTENTION)
    return STATE[state]


def present_upload(row: dict) -> dict:
    return {**row, "message": message(row["state"], row.get("reason"))}
