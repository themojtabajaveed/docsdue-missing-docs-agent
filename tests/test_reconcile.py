import sys, json, pathlib
ROOT = pathlib.Path(__file__).resolve().parents[1]; sys.path.insert(0, str(ROOT / "src" / "reconcile")); import reconcile
def run(case):
    d = ROOT / "data" / "recon_cases" / case
    return reconcile.reconcile(json.loads((d / "invoices.json").read_text()), reconcile.read_bank([d / "bank_2026-Q1.csv"])), json.loads((d / "expected.json").read_text())
def test_all_cases_match_ground_truth():
    for d in sorted((ROOT / "data" / "recon_cases").iterdir()):
        got, exp = run(d.name)
        assert sorted(m["file"] for m in got["matched"]) == sorted(exp["matched"]), d.name
        assert sorted(u["file"] for u in got["unmatched_invoices"]) == sorted(exp["unmatched"]), d.name
        assert sorted(x["file"] for x in got["duplicates"]) == sorted(exp["duplicates"]), d.name
        assert len(got["unmatched_bank_lines"]) >= len(exp["orphans"]), d.name
def test_reasons():
    got, _ = run("r3_amount_short"); assert got["unmatched_invoices"][0]["reason"] == "amount_differs"
    got, _ = run("r2_one_unpaid"); assert got["unmatched_invoices"][0]["reason"] == "no_bank_line"
if __name__ == "__main__": test_all_cases_match_ground_truth(); test_reasons(); print("ok reconcile")
