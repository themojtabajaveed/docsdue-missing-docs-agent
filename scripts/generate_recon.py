"""Generate 6 SYNTHETIC reconciliation cases with ground truth. Deterministic."""
import json, csv, random, pathlib, datetime as dt
random.seed(11)
OUT = pathlib.Path(__file__).resolve().parent.parent / "data" / "recon_cases"
SUP = ["Screwfix Direct (SYN)", "Toolstation (SYN)", "Adobe Subscription (SYN)", "BT Business (SYN)"]; CUS = ["Meridian Estates (SYN)", "Calder & Webb (SYN)", "Foxley Homes (SYN)"]
CASES = {  # name: (n_invoices, behaviour)
 "r1_all_paid": dict(n=6), "r2_one_unpaid": dict(n=6, unpaid=1), "r3_amount_short": dict(n=5, short=1),
 "r4_duplicate_invoice": dict(n=5, dup=1), "r5_late_payment": dict(n=5, late=1), "r6_mixed": dict(n=8, unpaid=1, short=1, dup=1, orphan=1)}
for name, c in CASES.items():
    d = OUT / name; d.mkdir(parents=True, exist_ok=True)
    invs, bank, truth = [], [], dict(matched=[], unmatched=[], duplicates=[], orphans=[])
    for i in range(c["n"]):
        sales = i % 2 == 0; cp = random.choice(CUS if sales else SUP); amt = round(random.uniform(80, 2500), 2)
        date = dt.date(2026, 1, 1) + dt.timedelta(days=random.randint(0, 60)); fn = f"{'sales' if sales else 'purchase'}_invoice_{i+1:02d}.txt"
        inv = dict(file=fn, doc_type="sales_invoice" if sales else "purchase_invoice", date=date.isoformat(), total=amt, counterparty=cp); invs.append(inv)
        (d / fn).write_text(f"*** SYNTHETIC ***\n{inv['doc_type'].upper().replace('_',' ')}\nDate: {date}\n{'Customer' if sales else 'Supplier'}: {cp}\nTotal GBP: {amt}\n")
        pay = date + dt.timedelta(days=random.randint(3, 25)); sign = 1 if sales else -1; paid = amt
        if c.get("unpaid") and i == 1: truth["unmatched"].append(fn); continue
        if c.get("short") and i == 3: paid = round(amt - 25, 2); truth["unmatched"].append(fn)
        elif c.get("late") and i == 2: pay = date + dt.timedelta(days=120); truth["unmatched"].append(fn)
        else: truth["matched"].append(fn)
        bank.append((pay.isoformat(), ("PAYMENT FROM " if sales else "CARD ") + cp, round(sign * paid, 2)))
        if c.get("dup") and i == 0:
            (d / "sales_invoice_01_copy.txt").write_text((d / fn).read_text()); invs.append(dict(inv, file="sales_invoice_01_copy.txt")); truth["duplicates"].append("sales_invoice_01_copy.txt")
    if c.get("orphan"): bank.append(("2026-02-14", "CARD Costa Meeting (SYN)", -18.4)); truth["orphans"].append("2026-02-14 Costa Meeting")
    bank.sort()
    with open(d / "bank_2026-Q1.csv", "w", newline="") as f:
        w = csv.writer(f); w.writerow(["*** SYNTHETIC ***"]); w.writerow(["date", "description", "amount_gbp", "balance_gbp"])
        for b in bank: w.writerow([b[0], b[1], b[2], 0])
    (d / "invoices.json").write_text(json.dumps(invs, indent=2)); (d / "expected.json").write_text(json.dumps(dict(synthetic=True, **truth), indent=2))
print("recon cases:", len(CASES))
