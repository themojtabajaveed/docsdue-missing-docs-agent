"""The checklist evaluation harness (src/requirements/evalset.py): frozen sets, the gate rule, reproducible scoring and the one-look held-out
discipline. Engine only; no model. Part of: make test-checklist."""
import copy, json
import pytest
from requirements import evalset as V, template as T


@pytest.fixture(scope="module")
def dev(): return json.loads((V.DATA / "dev_v1.json").read_text())


def test_the_sets_are_frozen_synthetic_and_sized_as_planned(dev):
    held = json.loads((V.DATA / "heldout_v1.json").read_text())
    assert dev["synthetic"] and held["synthetic"] and len(dev["jobs"]) == 40 and len(held["jobs"]) == 120
    assert "not reviewed by a person" in dev["label_provenance"].lower() and dev["content_sha256"] != held["content_sha256"]
    for ds in (dev, held):
        labels = [v for j in ds["jobs"] for v in j["expected"].values()]
        assert {"present", "missing", "not_applicable", "unknown"} <= set(labels), "every label class is exercised"
        assert all(set(d["valid_for"]) <= set(j["expected"]) for j in ds["jobs"] for d in j["documents"]), "evidence only for items the job expects"


def test_a_changed_set_is_refused(tmp_path, monkeypatch):
    d = tmp_path / "data"; d.mkdir()
    for n in ("dev_v1.json", "FROZEN.json"): (d / n).write_text((V.DATA / n).read_text())
    j = json.loads((d / "dev_v1.json").read_text()); j["jobs"][0]["expected"]["sales_invoices"] = "present"; (d / "dev_v1.json").write_text(json.dumps(j))
    monkeypatch.setattr(V, "DATA", d)
    with pytest.raises(SystemExit, match="FROZEN"): V.run("dev_v1", out_root=tmp_path / "o")


def test_the_held_out_set_needs_final_and_is_looked_at_once_per_engine(tmp_path, monkeypatch):
    with pytest.raises(SystemExit, match="--final"): V.run("heldout_v1", out_root=tmp_path / "o")
    with pytest.raises(SystemExit, match="held-out set"): V.run("dev_v1", final=True, out_root=tmp_path / "o")
    led = tmp_path / "ledger.json"
    led.write_text(json.dumps({"entries": [{"run_id": "x", "dataset": "heldout_v1", "engine_sha256": V.engine_sha()}]}))
    monkeypatch.setattr(V, "LEDGER", led)
    with pytest.raises(SystemExit, match="repeat-reason"): V.run("heldout_v1", final=True, out_root=tmp_path / "o")


def test_scoring_reproduces_and_the_dev_gate_passes(dev, tmp_path):
    d, rep = V.run("dev_v1", out_root=tmp_path)
    t = T.builtins()["vat_quarterly"]
    assert rep["results"] == {c: V.score(t, dev, c) for c in V.CONFIGS}
    assert rep["gate"]["passed"] and all(rep["results"][c]["false_complete"] == 0 for c in V.CONFIGS)
    assert (d / "report.md").read_text().count("| expected \\ engine |") == len(V.CONFIGS)


def test_the_gate_fails_on_a_single_false_complete_or_weak_recall():
    ok = {"missing": {"precision": 1.0, "recall": 1.0}, "false_complete": 0, "unknown_not_unclear": 0}
    results = {c: copy.deepcopy(ok) for c in V.CONFIGS}
    assert V.gate(results)["passed"]
    r1 = copy.deepcopy(results); r1["reviewed_noisy"]["false_complete"] = 1
    assert not V.gate(r1)["passed"]
    r2 = copy.deepcopy(results); r2["reviewed_labelled"]["missing"]["recall"] = 0.94
    assert not V.gate(r2)["passed"]
    r3 = copy.deepcopy(results); r3["auto_noisy"]["false_complete"] = 3
    assert V.gate(r3)["passed"], "reported configurations are not gated"


def test_a_false_complete_is_counted_when_evidence_is_not_valid(dev):
    t = T.builtins()["vat_quarterly"]
    j = copy.deepcopy(next(j for j in dev["jobs"] if j["expected"].get("bank_statements@main_current_account") == "missing" and j["facts"].get("bank_accounts") == ["Main current account"]))
    p = j["period"]
    j["documents"].append({"id": "zz", "filename": "fake.pdf", "upload_state": "clean", "truth": {"doc_type": "bank_statement"}, "valid_for": [],
                           "clean": {"extraction_state": "extracted", "doc_type": "bank_statement",
                                     "fields": {"addressed_to": {"status": "verified", "text": j["client"]}, "period_start": {"status": "verified", "date": p["start"]},
                                                "period_end": {"status": "verified", "date": p["end"]}}},
                           "noisy": {"extraction_state": "extracted", "doc_type": "bank_statement", "fields": {}}})
    r = V.score(t, {"jobs": [j]}, "auto_labelled")
    assert r["false_complete"] >= 1 and any(c["evidence_not_valid"] == ["zz"] for c in r["false_complete_cases"]), "a forged statement that fills the gap is caught as a false complete"
