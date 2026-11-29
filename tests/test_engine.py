import json, pathlib, sys
ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src" / "checklist"))
import engine

def load(cid):
    d = ROOT / "data" / "synthetic_clients" / cid
    return json.loads((d / "profile.json").read_text()), json.loads((d / "expected.json").read_text())

def issues(cid):
    p, e = load(cid)
    return {o["rule"]: o["status"] for o in engine.run(p, e["present"]) if o["status"] != "complete"}

def test_complete_clients():
    for cid in ("st01", "ltd01", "vat01"):
        assert issues(cid) == {}, cid

def test_gaps_detected():
    assert issues("st02") == {"bank_statements": "missing", "cis_statements": "missing"}
    assert issues("ltd02") == {"bank_statements": "missing", "stock": "missing", "payroll": "missing", "loans": "missing"}
    assert issues("vat02") == {"purchase_invoices": "unclear", "bank_statements": "missing", "credit_notes": "missing"}
    assert issues("vat03") == {"purchase_invoices": "missing", "flat_rate": "missing"}

def test_all_data_synthetic():
    for p in (ROOT / "data" / "synthetic_clients").rglob("*"):
        if p.suffix in (".txt", ".csv"):
            assert "SYNTHETIC" in p.read_text(), p
        if p.suffix == ".json":
            assert json.loads(p.read_text())["synthetic"] is True, p


def test_loan_agreement_alone_not_enough():
    p, e = load("ltd02"); assert "loan_agreement" in {d["doc_type"] for d in e["present"]}
    assert issues("ltd02")["loans"] == "missing"

if __name__ == "__main__":
    for n, f in list(globals().items()):
        if n.startswith("test_"): f(); print("ok", n)
