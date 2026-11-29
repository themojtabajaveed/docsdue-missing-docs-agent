"""Companies House lookup (free public API). Reads the real accounting period and deadlines for a company number
so the checklist knows WHICH months to expect, instead of assuming 6 Apr - 5 Apr.
Docs: https://developer-specs.company-information.service.gov.uk/companies-house-public-data-api/resources/companyprofile
Auth: HTTP Basic, API key as username, blank password. Key comes from env CH_API_KEY (never stored in the repo).
Usage: CH_API_KEY=... python src/companies_house/ch.py 12345678"""
import os, sys, json, datetime as dt
import httpx
BASE = "https://api.company-information.service.gov.uk"

class CompaniesHouseError(Exception): pass

def fetch_company(number, key=None, client=None):
    key = key or os.environ.get("CH_API_KEY")
    if not key: raise CompaniesHouseError("CH_API_KEY is not set")
    number = str(number).strip().upper().zfill(8) if str(number).strip().isdigit() else str(number).strip().upper()
    r = (client or httpx).get(f"{BASE}/company/{number}", auth=(key, ""), timeout=20)
    if r.status_code == 404: raise CompaniesHouseError(f"company {number} not found")
    if r.status_code == 401: raise CompaniesHouseError("Companies House rejected the API key (401)")
    if r.status_code == 429: raise CompaniesHouseError("Companies House rate limit hit (429); wait and retry")
    r.raise_for_status(); return r.json()

def summarise(p):
    a = p.get("accounts") or {}; nxt = a.get("next_accounts") or {}; last = a.get("last_accounts") or {}; ard = a.get("accounting_reference_date") or {}
    return dict(company_name=p.get("company_name"), company_number=p.get("company_number"), status=p.get("company_status"),
                accounting_reference_date=f"{ard.get('day')}/{ard.get('month')}" if ard else None,
                period_start=nxt.get("period_start_on"), period_end=nxt.get("period_end_on"), accounts_due=nxt.get("due_on") or a.get("next_due"),
                accounts_overdue=bool(nxt.get("overdue", a.get("overdue", False))), last_period_end=last.get("period_end_on"),
                confirmation_statement_due=(p.get("confirmation_statement") or {}).get("next_due"))

def months_between(start_iso, end_iso):
    s, e = dt.date.fromisoformat(start_iso), dt.date.fromisoformat(end_iso)
    return (e.year - s.year) * 12 + (e.month - s.month) + 1

def apply_to_profile(profile, summary):
    """Return a copy of an ltd profile whose monthly-coverage period comes from the real accounting period."""
    if not (summary["period_start"] and summary["period_end"]): raise CompaniesHouseError("no next accounting period on record")
    out = dict(profile); out["first_period"] = summary["period_start"][:7]; out["months"] = months_between(summary["period_start"], summary["period_end"])
    out["companies_house"] = summary; return out

if __name__ == "__main__":
    if len(sys.argv) < 2: sys.exit(__doc__)
    try: print(json.dumps(summarise(fetch_company(sys.argv[1])), indent=2))
    except CompaniesHouseError as e: sys.exit(f"error: {e}")
