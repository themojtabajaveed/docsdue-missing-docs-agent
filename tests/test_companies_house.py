import sys, json, pathlib
ROOT = pathlib.Path(__file__).resolve().parents[1]; sys.path.insert(0, str(ROOT / "src" / "companies_house")); sys.path.insert(0, str(ROOT / "src" / "checklist"))
import ch, engine
FIX = json.loads((ROOT / "tests/fixtures/ch_company_example.json").read_text())
class Resp:
    def __init__(s, code, body=None): s.status_code, s._b = code, body or {}
    def json(s): return s._b
    def raise_for_status(s): pass
class Fake:
    def __init__(s, code=200): s.code, s.calls = code, []
    def get(s, url, auth=None, timeout=None): s.calls.append((url, auth)); return Resp(s.code, FIX)
def test_summary_and_auth_shape():
    f = Fake(); s = ch.summarise(ch.fetch_company("0", key="K", client=f))
    assert f.calls[0][0].endswith("/company/00000000") and f.calls[0][1] == ("K", "")      # key as username, blank password
    assert s["period_start"] == "2025-04-01" and s["accounts_due"] == "2026-12-31" and s["accounting_reference_date"] == "31/03"
def test_errors():
    for code, word in ((404, "not found"), (401, "401"), (429, "rate limit")):
        try: ch.fetch_company("1", key="K", client=Fake(code)); raise AssertionError
        except ch.CompaniesHouseError as e: assert word in str(e)
    try: ch.fetch_company("1", key=None); raise AssertionError
    except ch.CompaniesHouseError: pass
def test_non_march_year_end_drives_checklist():
    fx = json.loads(json.dumps(FIX)); a = fx["accounts"]; a["next_accounts"].update(period_start_on="2025-07-01", period_end_on="2026-06-30")
    s = ch.summarise(fx); p = ch.apply_to_profile(json.loads((ROOT / "data/synthetic_clients/ltd01/profile.json").read_text()), s)
    assert p["first_period"] == "2025-07" and p["months"] == 12
    docs = [dict(doc_type="bank_statement", period=f"2025-{m:02d}") for m in range(7, 13)] + [dict(doc_type="bank_statement", period=f"2026-{m:02d}") for m in range(1, 4)]
    r = {x["rule"]: x for x in engine.run(p, docs + [dict(doc_type="sales_invoice"), dict(doc_type="purchase_invoice"), dict(doc_type="prior_accounts"), dict(doc_type="dividend_voucher")])}
    assert r["bank_statements"]["status"] == "missing" and "2026-04" in r["bank_statements"]["detail"] and "2026-06" in r["bank_statements"]["detail"]
if __name__ == "__main__": test_summary_and_auth_shape(); test_errors(); test_non_march_year_end_drives_checklist(); print("ok companies house")
