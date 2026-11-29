"""Rule-based checks on an extraction. Deterministic; the AI only reads, these decide what to flag."""
import re
def norm(s): return re.sub(r"[^a-z0-9]", "", (s or "").lower().replace("(synthetic)", "").replace("(syn)", ""))
def issues(ext, client_name, period):
    """ext: extraction dict. period: (start_iso, end_iso). Returns one of none|wrong_year|wrong_client|not_a_business_doc (first match wins)."""
    if ext.get("doc_type") in (None, "other"): return "not_a_business_doc"
    to = ext.get("addressed_to")
    if to and norm(to) != norm(client_name): return "wrong_client"
    d = ext.get("date")
    if d and not (period[0] <= d <= period[1]): return "wrong_year"
    return "none"
