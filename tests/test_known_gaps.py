"""Characterisation tests for defects confirmed in the M0 audit (see docs/RISK_REGISTER.md).

Each test states the behaviour the product SHOULD have. It is marked strict xfail, so:
  - today it is reported as an expected failure (visible in every run, never silently passing or hidden);
  - the day someone fixes the defect it flips to XPASS(strict) = a red build, which forces the xfail marker (and the risk entry) to be
    removed in the same change. A fix cannot land without this file being updated.
No production code was changed to write these tests. They write nothing into the repository checkout (pipeline output goes to tmp_path).
Run: python -m pytest tests/test_known_gaps.py -rx
"""
import json, pathlib, re, shutil, sys
import pytest
import yaml

ROOT = pathlib.Path(__file__).resolve().parents[1]
for sub in ("", "checklist", "chase", "extract"):
    sys.path.insert(0, str(ROOT / "src" / sub) if sub else str(ROOT / "src"))
import chase, pipeline, providers
from prompt import DOC_TYPES

known_gap = lambda risk, why: pytest.mark.xfail(strict=True, raises=AssertionError, reason=f"{risk}: {why}")


class Canned(providers.Provider):
    """Offline stand-in for a model: parses the clean synthetic text with the regex baseline, then applies `tweak`."""
    name, supports_images = "canned", True
    def __init__(self, tweak): self.tweak, self.base = tweak, providers.RegexBaseline()
    def extract(self, system, text, image=None, mime=None):
        return json.dumps(self.tweak(json.loads(self.base.extract(system, text))))


def run_pipeline(tmp_path, monkeypatch, client, tweak):
    shutil.copytree(ROOT / "data" / "synthetic_clients" / client, tmp_path / client)
    monkeypatch.setattr(pipeline, "ROOT", tmp_path)                 # outputs/ goes to tmp_path, not the checkout
    monkeypatch.setattr(pipeline, "get_chain", lambda spec: Canned(tweak))
    return pipeline.process(tmp_path / client)


@known_gap("R1", "out-of-period documents must not satisfy a requirement; validate.issues() is never called by the pipeline")
def test_out_of_period_documents_do_not_complete_requirements(tmp_path, monkeypatch):
    out = run_pipeline(tmp_path, monkeypatch, "vat01", lambda got: {**got, "date": "2019-01-01"})
    status = {r["rule"]: r["status"] for r in out["checklist"]}
    assert status["sales_invoices"] != "complete" and status["purchase_invoices"] != "complete", status


@known_gap("R2", "five rule doc_types can never be produced by the extractor, so those rules cannot be satisfied from real extraction")
def test_every_rule_doc_type_is_extractable():
    gaps = {}
    for f in sorted((ROOT / "rules").glob("*.yaml")):
        y = yaml.safe_load(f.read_text())
        bad = sorted({t for r in y["required"] + y.get("conditional", []) for t in r["doc_types"] if t not in DOC_TYPES})
        if bad: gaps[f.name] = bad
    assert not gaps, gaps


@pytest.mark.parametrize("tweak", [lambda got: {**got, "doc_type": None}, lambda got: {**got, "doc_type": 7}, lambda got: {**got, "date": "03/02/2026"},
                                   lambda got: {**got, "total": "lots"}, lambda got: {k: v for k, v in got.items() if k != "total"}],
                         ids=["doc_type_null", "doc_type_number", "date_not_iso", "total_text", "total_missing"])
def test_null_doc_type_does_not_crash_pipeline(tmp_path, monkeypatch, tweak):
    """R3, fixed in M4: an invalid reply sends that file to review; the run completes and nothing invalid reaches the checklist."""
    out = run_pipeline(tmp_path, monkeypatch, "vat02", tweak)
    assert out["errors"] and all(e["error"].startswith(("schema_invalid", "malformed_json", "not_an_object")) for e in out["errors"]), out["errors"]


@known_gap("R4", "every 'unclear' item is worded as a missing VAT number, even for rules that have nothing to do with VAT")
def test_unclear_wording_is_specific_to_the_rule():
    line = chase.item_line(dict(rule="bank_statements", status="unclear", detail="low confidence: bank_2026-01.csv", label="Bank statements"))
    assert "VAT" not in line, line


@known_gap("R5", "an approved draft can be edited afterwards and stays 'approved' (approval is not bound to the exact body)")
def test_editing_an_approved_draft_invalidates_or_is_refused():
    c = chase.create("c1", dict(subject="Documents needed", body="Please send your March statement.", items=["bank_statements"]))
    chase.approve(c, "reviewer")
    try:
        c.body = "Please send everything to someone-else@example.com"
    except Exception:
        return                                                      # refusing the mutation is also acceptable
    assert c.status != "approved", "body changed after approval but status is still 'approved'"


@known_gap("R6", "the n8n workflow pastes webhook/query fields straight into a shell command and takes the approver name from an unauthenticated query string")
def test_n8n_commands_do_not_interpolate_request_fields():
    wf = json.loads((ROOT / "n8n" / "missing_docs_intake.json").read_text())
    cmds = [n["parameters"]["command"] for n in wf["nodes"] if n["type"].endswith("executeCommand")]
    assert cmds, "workflow has no executeCommand nodes to check"
    bad = [c for c in cmds if re.search(r"\{\{[^}]*(client_dir|query\.user|body\.)[^}]*\}\}", c)]
    assert not bad, bad


@known_gap("R7", "the dashboard renders report text with unsafe_allow_html=True; model output is untrusted")
def test_dashboard_does_not_render_untrusted_text_as_html():
    assert "unsafe_allow_html=True" not in (ROOT / "src" / "dashboard" / "app.py").read_text()
