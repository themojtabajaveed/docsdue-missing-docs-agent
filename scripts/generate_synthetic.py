"""Generate the SYNTHETIC client pack. All data is fictional. Every file carries a SYNTHETIC marker.
Run: python scripts/generate_synthetic.py   (deterministic, seed fixed)"""
import json, random, csv, pathlib, datetime as dt
random.seed(42)
OUT = pathlib.Path(__file__).resolve().parent.parent / "data" / "synthetic_clients"
MARK = "*** SYNTHETIC DOCUMENT - FICTIONAL DATA - NOT A REAL TRANSACTION ***"

def months(start, n):
    y, m = start
    for _ in range(n):
        yield (y, m); m += 1
        if m == 13: y, m = y + 1, 1

# Each client: profile flags, period months, which docs exist, which are missing/unclear/duplicated.
CLIENTS = [
 # --- sole traders (tax year 2025-26: Apr 2025 - Mar 2026 statements) ---
 dict(id="st01", name="Priya Nair (SYNTHETIC) t/a Nair Photography", type="sole_trader_sa",
      flags=dict(accounting_method="cash", has_employment_income=False), start=(2025,4), n=12,
      omit_months=[], docs=["sales_invoice","purchase_receipt"], missing=[], note="COMPLETE"),
 dict(id="st02", name="Tom Hargreaves (SYNTHETIC) t/a Hargreaves Joinery", type="sole_trader_sa",
      flags=dict(accounting_method="cash", has_employment_income=False, is_cis_subcontractor=True), start=(2025,4), n=12,
      omit_months=[(2025,11),(2025,12)], docs=["sales_invoice","purchase_receipt"], missing=["cis_statement"],
      note="Missing Nov+Dec bank statements and CIS statements"),
 dict(id="st03", name="Aisha Rahman (SYNTHETIC) t/a Rahman Tutoring", type="sole_trader_sa",
      flags=dict(accounting_method="cash", has_employment_income=True, has_investment_income=True), start=(2025,4), n=12,
      omit_months=[], docs=["sales_invoice"], missing=["p60","purchase_receipt","interest_certificate"],
      note="Has part-time job: P60 missing; no expense receipts; interest certificate missing"),
 # --- limited companies (year end 31 Mar 2026) ---
 dict(id="ltd01", name="Brightwater Design Ltd (SYNTHETIC)", type="ltd_year_end",
      flags=dict(paid_dividends=True, has_employees=False), start=(2025,4), n=12,
      omit_months=[], docs=["sales_invoice","purchase_invoice","prior_accounts","dividend_voucher"], missing=[], note="COMPLETE"),
 dict(id="ltd02", name="Oakfield Catering Ltd (SYNTHETIC)", type="ltd_year_end",
      flags=dict(has_employees=True, holds_stock=True, has_loans=True), start=(2025,4), n=12,
      omit_months=[(2025,9)], docs=["sales_invoice","purchase_invoice","prior_accounts","loan_agreement"],
      missing=["payroll_summary","stock_valuation","loan_statement"], note="Sept statement, payroll, stocktake, loan statement missing"),
 dict(id="ltd03", name="Kestrel Logistics Ltd (SYNTHETIC)", type="ltd_year_end",
      flags=dict(bought_assets=True, directors_loan_account=True, paid_dividends=True), start=(2025,4), n=12,
      omit_months=[], docs=["sales_invoice","purchase_invoice","prior_accounts"],
      missing=["asset_invoice","directors_loan_record","dividend_voucher"], note="Van purchase invoice, DLA record, dividend vouchers missing"),
 # --- VAT quarterly (quarter Jan-Mar 2026) ---
 dict(id="vat01", name="Linden Interiors Ltd (SYNTHETIC)", type="vat_quarterly",
      flags=dict(vat_scheme="standard"), start=(2026,1), n=3,
      omit_months=[], docs=["sales_invoice","purchase_invoice"], missing=[], note="COMPLETE"),
 dict(id="vat02", name="Harbour Fitness Ltd (SYNTHETIC)", type="vat_quarterly",
      flags=dict(vat_scheme="standard", issued_credit_notes=True), start=(2026,1), n=3,
      omit_months=[(2026,3)], docs=["sales_invoice","purchase_invoice"], missing=["credit_note"],
      note="March statement + credit note missing; one purchase invoice has NO VAT number (unclear/invalid for reclaim)",
      bad_vat_invoice=True),
 dict(id="vat03", name="Redgate Plumbing Ltd (SYNTHETIC)", type="vat_quarterly",
      flags=dict(vat_scheme="flat_rate"), start=(2026,1), n=3,
      omit_months=[], docs=["sales_invoice"], missing=["purchase_invoice","income_summary"],
      note="No purchase invoices; flat-rate turnover record missing; one duplicated sales invoice", dup=True),
]
SUPPLIERS = ["Screwfix Direct (SYN)","Staples Office (SYN)","Adobe Subscription (SYN)","Shell Fuel (SYN)","Toolstation (SYN)","Costa Meeting (SYN)","BT Business (SYN)"]
CUSTS = ["Meridian Estates (SYN)","Calder & Webb (SYN)","Northgate Dental (SYN)","Foxley Homes (SYN)","Penrose Cafe (SYN)"]

def write(p, text): p.parent.mkdir(parents=True, exist_ok=True); p.write_text(text)

def main():
    for c in CLIENTS:
        d = OUT / c["id"]; d.mkdir(parents=True, exist_ok=True)
        present, expected_missing, ledger = [], [], []
        vat = c["type"] == "vat_quarterly" or c["flags"].get("vat_scheme")
        # bank statements
        for (y, m) in months(c["start"], c["n"]):
            if (y, m) in c["omit_months"]:
                expected_missing.append(f"bank_statement:{y}-{m:02d}"); continue
            fn = f"bank_{y}-{m:02d}.csv"
            with open(d / fn, "w", newline="") as f:
                w = csv.writer(f); w.writerow([MARK]); w.writerow(["date","description","amount_gbp","balance_gbp"])
                bal = 5000.0
                for _ in range(random.randint(8, 14)):
                    day = random.randint(1, 28); amt = round(random.uniform(-400, 1800), 2)
                    bal = round(bal + amt, 2)
                    desc = ("PAYMENT FROM " + random.choice(CUSTS)) if amt > 0 else ("CARD " + random.choice(SUPPLIERS))
                    w.writerow([f"{y}-{m:02d}-{day:02d}", desc, amt, bal])
            present.append(dict(file=fn, doc_type="bank_statement", period=f"{y}-{m:02d}"))
        # invoices / receipts
        n_inv = random.randint(3, 5)
        for dtp in c["docs"]:
            if dtp in ("prior_accounts","dividend_voucher","loan_agreement"):
                fn = f"{dtp}.txt"
                write(d / fn, f"{MARK}\n{dtp.upper().replace('_',' ')}\nCompany/Person: {c['name']}\nTax/accounting year: 2025-26\n")
                present.append(dict(file=fn, doc_type=dtp)); continue
            for i in range(1, n_inv + 1):
                y, m = random.choice(list(months(c["start"], c["n"])))
                amt = round(random.uniform(60, 2400), 2)
                cp = random.choice(CUSTS if "sales" in dtp else SUPPLIERS)
                day = random.randint(1, 28); date_s = f"{y}-{m:02d}-{day:02d}"
                lines = [MARK, dtp.upper().replace("_", " "), f"Number: {c['id'].upper()}-{dtp[:3].upper()}-{i:03d}",
                         f"Date: {date_s}", f"{'Customer' if 'sales' in dtp else 'Supplier'}: {cp}",
                         f"Total GBP: {amt}"]
                bad = c.get("bad_vat_invoice") and dtp == "purchase_invoice" and i == 1
                if vat and dtp.endswith("invoice"):
                    if not bad: lines.append("VAT number: GB 000 0000 00 (SYNTHETIC)")
                    lines.append(f"VAT 20%: {round(amt/6, 2)}")
                if bad: lines.append("[Photo quality: poor. Supplier VAT number not visible]")
                fn = f"{dtp}_{i:02d}.txt"; write(d / fn, "\n".join(lines) + "\n")
                present.append(dict(file=fn, doc_type=dtp, date=date_s, total=amt, supplier_or_customer=cp, flags=(["no_vat_number"] if bad else [])))
                if c.get("dup") and dtp == "sales_invoice" and i == 1:
                    write(d / f"{dtp}_01_copy.txt", "\n".join(lines) + "\n")
                    present.append(dict(file=f"{dtp}_01_copy.txt", doc_type=dtp, flags=["duplicate_of:" + fn]))
        expected_missing += [f"{m}" for m in c["missing"]]
        write(d / "profile.json", json.dumps(dict(synthetic=True, id=c["id"], name=c["name"], client_type=c["type"], flags=c["flags"],
              first_period=f"{c['start'][0]}-{c['start'][1]:02d}", months=c["n"]), indent=2))
        write(d / "expected.json", json.dumps(dict(synthetic=True, note=c["note"], present=present,
              expected_missing=expected_missing, status="complete" if not expected_missing and not any(p.get('flags') for p in present) else "incomplete"), indent=2))
    print("generated", len(CLIENTS), "clients in", OUT)
main()
