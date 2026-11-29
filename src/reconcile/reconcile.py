"""Light reconciliation: match invoices to bank lines. Informational only. No accounting judgement, no tax advice.
Sales invoice <-> bank credit; purchase invoice/receipt <-> bank debit. Match = same amount (+-0.5p), counterparty name in the
bank description, bank date 0..60 days after the document date. Each bank line matches at most once."""
import csv, datetime as dt, pathlib, re

def _d(s): return dt.date.fromisoformat(s)
def norm(s): return re.sub(r"[^a-z0-9]", "", s.lower().replace("(syn)", ""))

def read_bank(paths):
    lines = []
    for p in paths:
        with open(p, newline="") as f:
            rows = list(csv.reader(f))
        hdr = next(i for i, r in enumerate(rows) if r and r[0] == "date")
        for r in rows[hdr + 1:]:
            lines.append(dict(date=r[0], desc=r[1], amount=float(r[2]), file=pathlib.Path(p).name))
    return lines

def reconcile(invoices, bank, window_days=60):
    """invoices: dicts with file, doc_type, date, total, counterparty. Returns matches + exceptions."""
    used, matches, unmatched, dups, seen = set(), [], [], [], {}
    for inv in sorted(invoices, key=lambda i: i["date"]):
        key = (inv["doc_type"], inv["date"], round(inv["total"], 2), norm(inv["counterparty"]))
        if key in seen: dups.append(dict(file=inv["file"], duplicate_of=seen[key])); continue
        seen[key] = inv["file"]
        sign = 1 if "sales" in inv["doc_type"] else -1
        cand = [(i, b) for i, b in enumerate(bank) if i not in used and abs(b["amount"] - sign * inv["total"]) < 0.005
                and norm(inv["counterparty"]) in norm(b["desc"]) and 0 <= (_d(b["date"]) - _d(inv["date"])).days <= window_days]
        if cand:
            i, b = min(cand, key=lambda x: _d(x[1]["date"])); used.add(i); matches.append(dict(file=inv["file"], bank_file=b["file"], bank_date=b["date"], amount=b["amount"]))
        else:
            near = [b for i, b in enumerate(bank) if i not in used and norm(inv["counterparty"]) in norm(b["desc"]) and abs(abs(b["amount"]) - inv["total"]) <= 0.05 * inv["total"]]
            unmatched.append(dict(file=inv["file"], reason="amount_differs" if near else "no_bank_line", counterparty=inv["counterparty"], total=inv["total"]))
    orphans = [b for i, b in enumerate(bank) if i not in used]
    return dict(matched=matches, unmatched_invoices=unmatched, duplicates=dups, unmatched_bank_lines=orphans)
