"""Generate the synthetic checklist evaluation sets (M5): VAT-quarter jobs with documents whose TRUTH is known by construction, and the extraction
a reader would report for each document twice: as labelled (exactly the truth) and with M4-style errors injected (unchecked fields, OCR damage to
names, ambiguous dates, failed reads, and rare checked-but-wrong values, R39).

Labels are written by this generator ("by construction"); no person reviewed them (R23). Each job's expected checklist says, for every item, whether
valid evidence for it is in the pack ('present'), not ('missing'), whether the item does not apply ('not_applicable'), or whether its question is
unanswered ('unknown'). For a bank-statement item 'present' means valid statements cover every day of the period.

  python scripts/generate_checklist_sets.py            write data/checklist_eval/{dev_v1,heldout_v1}.json (refuses to change a frozen set)
  python scripts/generate_checklist_sets.py --freeze   (re)write data/checklist_eval/FROZEN.json"""
import argparse, datetime as dt, hashlib, json, pathlib, random, sys
ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
from requirements import periods as P                                                                     # noqa: E402
from requirements.engine import slug                                                                      # noqa: E402

OUT = ROOT / "data" / "checklist_eval"
SETS = {"dev_v1": dict(seed=51001, jobs=40), "heldout_v1": dict(seed=51002, jobs=120)}
CLIENTS = ["Marlowe Trading Ltd (SYN)", "Ashdown Bakery Ltd (SYN)", "Kestrel Joinery (SYN)", "Pemberton & Rye Ltd (SYN)", "Quarry Lane Dental (SYN)"]
OTHERS = ["Ridgeway Plumbing Ltd (SYN)", "Orchard Lane Cafe Ltd (SYN)", "Bramwell Print Ltd (SYN)"]
SUPPLIERS = ["Halden Tools (SYN)", "Corvin Stationery (SYN)", "Greystone Telecom (SYN)"]
D = dt.date
DAY = dt.timedelta(days=1)


def damage(name, r):
    for a, b in (("l", "1"), ("o", "0"), ("S", "5")):
        if a in name: return name.replace(a, b, 1)
    return name + "."


def field(status, **kw): return {"status": status, "date": None, "alternatives": [], "amount": None, "currency": None, "text": None, **kw}


def clean_fields(t):
    """What a perfect reader reports: every value as true, every value checked."""
    f = {"addressed_to": field("verified", text=t["addressed_to"])}
    if t["doc_type"] == "bank_statement":
        f["period_start"] = field("verified", date=t["period_start"]); f["period_end"] = field("verified", date=t["period_end"])
    else: f["document_date"] = field("verified", date=t["date"])
    return f


def noisy(t, r, stats):
    """The same document as an imperfect reader reports it (M4 error modes). Returns (extraction_state, doc_type, fields)."""
    if r.random() < 0.03: stats["failed_read"] += 1; return "failed_recoverable", None, {}
    f = clean_fields(t)
    dt_ = t["doc_type"]
    if dt_ in ("purchase_invoice", "purchase_receipt") and r.random() < 0.06: dt_ = "purchase_receipt" if dt_ == "purchase_invoice" else "purchase_invoice"; stats["type_swap_same_item"] += 1
    if r.random() < 0.03: dt_ = "other"; stats["type_other"] += 1
    if r.random() < 0.08: f["addressed_to"] = field("verified", text=damage(t["addressed_to"], r)); stats["name_damaged"] += 1
    for k in [k for k in f if k != "addressed_to"]:
        d = D.fromisoformat(f[k]["date"])
        x = r.random()
        if x < 0.12: f[k]["status"] = "needs_review"; stats["date_unchecked"] += 1
        elif x < 0.20 and d.day <= 12 and d.day != d.month:
            alt = D(d.year, d.day, d.month); f[k] = field("needs_review", date=f[k]["date"], alternatives=[alt.isoformat()]); stats["date_ambiguous"] += 1
        elif x < 0.22:                                                             # R39: checked against the page, and still the wrong value
            f[k]["date"] = (d + dt.timedelta(days=r.choice([-31, 31]))).isoformat(); stats["checked_but_wrong"] += 1
    if r.random() < 0.05: f["addressed_to"]["status"] = "needs_review"; stats["name_unchecked"] += 1
    return "extracted", dt_, f


class Gen:
    def __init__(self, seed): self.r = random.Random(seed); self.n = 0; self.stats = {k: 0 for k in ("failed_read", "type_swap_same_item", "type_other", "name_damaged", "date_unchecked", "date_ambiguous", "checked_but_wrong", "name_unchecked")}

    def doc(self, truth, valid_for, upload="clean"):
        self.n += 1
        did = f"d{self.n:05d}"
        st, typ, nf = noisy(truth, self.r, self.stats) if upload == "clean" else (None, None, {})
        return {"id": did, "filename": f"{truth['doc_type']}_{self.n}.pdf", "upload_state": upload, "truth": truth, "valid_for": sorted(valid_for),
                "clean": {"extraction_state": "extracted" if upload == "clean" else None, "doc_type": truth["doc_type"] if upload == "clean" else None,
                          "fields": clean_fields(truth) if upload == "clean" else {}},
                "noisy": {"extraction_state": st, "doc_type": typ, "fields": nf}}

    def day(self, p, outside=False):
        if outside:
            return (p.start - dt.timedelta(days=self.r.randint(1, 60))) if self.r.random() < 0.5 else (p.end + dt.timedelta(days=self.r.randint(1, 60)))
        return p.start + dt.timedelta(days=self.r.randint(0, (p.end - p.start).days))

    def job(self, i):
        r = self.r
        y, m = r.randint(2024, 2026), r.choice([1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12])
        s = D(y, m, 1); p = P.Range(s, P.month_end(P.add_months(s, 2)))
        client = r.choice(CLIENTS)
        facts, expected, docs, decisions = {}, {}, [], []
        accounts = ["Main current account"] if r.random() < 0.75 else ["Main current account", "Savings account"]
        if r.random() < 0.9: facts["bank_accounts"] = accounts
        cn = r.random()
        if cn < 0.75: facts["issued_credit_notes"] = cn < 0.25
        sch = r.random()
        if sch < 0.85: facts["vat_scheme"] = "standard" if sch < 0.7 else "flat_rate"
        # ---- bank statements, per account
        units = [f"bank_statements@{slug(a)}" for a in accounts] if "bank_accounts" in facts else ["bank_statements"]
        for u, acct in zip(units, accounts):
            pattern = r.choice(["full_one", "full_monthly", "missing_month", "day_gap", "none", "overlap", "out_only", "wrong_client_only"])
            ranges, valid = [], True
            months = [P.Range(P.add_months(p.start, k), P.month_end(P.add_months(p.start, k))) for k in range(3)]
            if pattern == "full_one": ranges = [p]
            elif pattern == "full_monthly": ranges = months
            elif pattern == "missing_month": ranges = [x for k, x in enumerate(months) if k != r.randint(0, 2)]
            elif pattern == "day_gap": cut = p.start + dt.timedelta(days=r.randint(10, 70)); ranges = [P.Range(p.start, cut - DAY), P.Range(cut + DAY, p.end)]
            elif pattern == "overlap": a = p.start + dt.timedelta(days=40); ranges = [P.Range(p.start, a), P.Range(a - dt.timedelta(days=10), p.end), months[0]]
            elif pattern == "out_only": ranges = [P.Range(p.start - dt.timedelta(days=92), p.start - DAY)]; valid = False
            elif pattern == "wrong_client_only": ranges = [p]; valid = False
            covered = []
            for rg in ranges:
                to = r.choice(OTHERS) if pattern == "wrong_client_only" else client
                t = {"doc_type": "bank_statement", "addressed_to": to, "period_start": rg.start.isoformat(), "period_end": rg.end.isoformat(), "account": acct}
                docs.append(self.doc(t, [u] if valid else []))
                if valid: covered.append(rg)
            if r.random() < 0.2 and docs: docs.append({**self.doc(docs[-1]["truth"], [], upload="duplicate"), "duplicate_of": docs[-1]["id"]})
            if "bank_accounts" not in facts: expected[u] = "present" if valid and not P.gaps(p, covered) else "missing"
            else: expected[u] = "present" if valid and not P.gaps(p, covered) else "missing"
        # ---- purchase and sales invoices
        for item, kinds in (("purchase_invoices", ["purchase_invoice", "purchase_receipt"]), ("sales_invoices", ["sales_invoice"])):
            k = r.choice([0, 0, 1, 2, 3])
            for _ in range(k):
                kind = r.choice(kinds)
                to = client if item == "purchase_invoices" else r.choice(SUPPLIERS)      # a sales invoice is addressed to the customer; the client issued it
                docs.append(self.doc({"doc_type": kind, "addressed_to": to, "date": self.day(p).isoformat()}, [item]))
            for _ in range(r.choice([0, 0, 1, 2])):                                       # distractors: never valid evidence
                kind = r.choice(kinds); bad = r.choice(["outside", "wrong_client"] if item == "purchase_invoices" else ["outside"])
                to = r.choice(OTHERS) if bad == "wrong_client" else (client if item == "purchase_invoices" else r.choice(SUPPLIERS))
                docs.append(self.doc({"doc_type": kind, "addressed_to": to, "date": self.day(p, outside=bad == "outside").isoformat()}, []))
            expected[item] = "present" if k else "missing"
            if k and r.random() < 0.5: decisions.append({"item": item, "action": "confirm_set_complete"})        # the practitioner confirmed the set
        # ---- conditional items
        if "issued_credit_notes" not in facts: expected["credit_notes"] = "unknown"
        elif not facts["issued_credit_notes"]: expected["credit_notes"] = "not_applicable"
        else:
            k = r.choice([0, 1, 2])
            for _ in range(k): docs.append(self.doc({"doc_type": "credit_note", "addressed_to": r.choice([client, r.choice(SUPPLIERS)]), "date": self.day(p).isoformat()}, ["credit_notes"]))
            expected["credit_notes"] = "present" if k else "missing"
            if k and r.random() < 0.5: decisions.append({"item": "credit_notes", "action": "confirm_set_complete"})
        if "vat_scheme" not in facts: expected["flat_rate_turnover"] = expected["retail_takings"] = "unknown"
        else:
            expected["retail_takings"] = "not_applicable"
            if facts["vat_scheme"] != "flat_rate": expected["flat_rate_turnover"] = "not_applicable"
            else:
                if r.random() < 0.6: docs.append(self.doc({"doc_type": "income_summary", "addressed_to": client, "date": self.day(p).isoformat()}, ["flat_rate_turnover"])); expected["flat_rate_turnover"] = "present"
                else: expected["flat_rate_turnover"] = "missing"
        r.shuffle(docs)
        return {"id": f"job{i:03d}", "client": client, "period": {"start": p.start.isoformat(), "end": p.end.isoformat()}, "facts": facts,
                "documents": docs, "practitioner_decisions": decisions, "expected": dict(sorted(expected.items()))}


def build(name):
    cfg = SETS[name]; g = Gen(cfg["seed"])
    jobs = [g.job(i) for i in range(cfg["jobs"])]
    body = {"name": name, "synthetic": True, "template": "vat_quarterly", "generator": {"script": "scripts/generate_checklist_sets.py", "seed": cfg["seed"]},
            "label_provenance": "generator_by_construction: which documents are valid evidence for which item is known because the generator made them. Not reviewed by a person (R23).",
            "noise_injected": g.stats, "jobs": jobs}
    body["content_sha256"] = hashlib.sha256(json.dumps(jobs, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
    return body


def main():
    ap = argparse.ArgumentParser(); ap.add_argument("--freeze", action="store_true"); a = ap.parse_args()
    OUT.mkdir(parents=True, exist_ok=True)
    frozen_p = OUT / "FROZEN.json"
    frozen = json.loads(frozen_p.read_text())["content_sha256"] if frozen_p.exists() else {}
    built = {n: build(n) for n in SETS}
    for n, b in built.items():
        if n in frozen and frozen[n] != b["content_sha256"] and not a.freeze: raise SystemExit(f"{n} would change a frozen set (rerun with --freeze only if intended)")
    for n, b in built.items():
        (OUT / f"{n}.json").write_text(json.dumps(b, indent=1, sort_keys=True) + "\n")
        exp = [v for j in b["jobs"] for v in j["expected"].values()]
        print(f"{n}: {len(b['jobs'])} jobs, {sum(len(j['documents']) for j in b['jobs'])} documents, {len(exp)} item labels "
              f"({ {k: exp.count(k) for k in sorted(set(exp))} }), sha {b['content_sha256'][:12]}")
    if a.freeze:
        frozen_p.write_text(json.dumps({"content_sha256": {n: b["content_sha256"] for n, b in built.items()},
                                        "note": "Changing a hash here is a reviewed, deliberate act: it redefines the benchmark."}, indent=1) + "\n")
        print("wrote", frozen_p.relative_to(ROOT))


if __name__ == "__main__": main()
