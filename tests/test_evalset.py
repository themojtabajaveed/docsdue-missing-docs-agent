import sys, json, pathlib
ROOT = pathlib.Path(__file__).resolve().parents[1]; sys.path.insert(0, str(ROOT / "src")); import validate
def test_labels_consistent():
    lab = json.loads((ROOT / "data/evalset/labels.json").read_text()); docs = lab["docs"]
    assert 40 <= len(docs) <= 60 and lab["synthetic"] is True
    for d in docs:
        assert (ROOT / "data/evalset" / d["file"]).exists()
        if d["issue"] == "wrong_year": assert not (lab["period"][0] <= d["date"] <= lab["period"][1])
        if d["issue"] == "none": assert lab["period"][0] <= d["date"] <= lab["period"][1]
def test_validate_rules_on_ground_truth():
    lab = json.loads((ROOT / "data/evalset/labels.json").read_text())
    for d in lab["docs"]: assert validate.issues(d, lab["client"], tuple(lab["period"])) == d["issue"], d["file"]
if __name__ == "__main__": test_labels_consistent(); test_validate_rules_on_ground_truth(); print("ok evalset")
