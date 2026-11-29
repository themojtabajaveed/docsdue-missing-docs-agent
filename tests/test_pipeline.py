import sys, json, pathlib
ROOT = pathlib.Path(__file__).resolve().parents[1]; sys.path.insert(0, str(ROOT / "src")); sys.path.insert(0, str(ROOT / "src" / "checklist"))
import pipeline, engine

def test_pipeline_matches_ground_truth_checklist():
    """With the clean-text baseline extractor, the full pipeline must reach the same verdicts as the ground-truth run."""
    for c in sorted((ROOT / "data" / "synthetic_clients").iterdir()):
        out = pipeline.process(c)
        p = json.loads((c / "profile.json").read_text()); e = json.loads((c / "expected.json").read_text())
        truth = {r["rule"]: r["status"] for r in engine.run(p, e["present"])}
        got = {r["rule"]: r["status"] for r in out["checklist"]}
        assert truth == got, (c.name, truth, got)
def test_chase_only_when_needed():
    assert pipeline.process(ROOT / "data/synthetic_clients/st01")["chase_status"] == "nothing_to_chase"
    assert pipeline.process(ROOT / "data/synthetic_clients/st02")["chase_status"] == "awaiting_human_approval"
if __name__ == "__main__":
    test_pipeline_matches_ground_truth_checklist(); test_chase_only_when_needed(); print("ok pipeline")
