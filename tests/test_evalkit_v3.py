"""The eval kit on the M4 path (prompt v3, strict schema, evidence checks), driven against the loopback fake provider so it runs offline. This tests
the HARNESS (what is sent, how it is scored, what the report records), never a model: the fake is not a model and its scores mean nothing.
Part of: make test-extraction."""
import json
import pytest
from evalkit import cli, ledger, metrics, runner, v3
from extraction import ops, prompt
from fake_provider import FakeProvider


@pytest.fixture
def fake():
    with FakeProvider(key="test-gemini-key-not-real") as f: yield f


@pytest.fixture
def v3env(fake, monkeypatch, tmp_path):
    monkeypatch.setenv("GEMINI_API_KEY", "test-gemini-key-not-real")
    monkeypatch.setenv("MDA_PROVIDER_URL_GEMINI", fake.url)
    monkeypatch.setattr(v3, "RUNS", tmp_path / "runs")
    monkeypatch.setattr(ledger, "LEDGER", tmp_path / "ledger.json")
    return tmp_path


def run_dev(tmp, run_id="dev_v1__v3__fake"):
    rc = cli.main(["run", "--dataset", "data/eval/manifests/dev_v1.json", "--provider", "gemini:gemini-3.5-flash-lite", "--confirm-synthetic", "--schema", "v3",
                   "--sleep", "0", "--run-id", run_id])
    assert rc == 0
    d = tmp / "runs" / run_id
    return d, json.loads((d / "report.json").read_text()), [json.loads(l) for l in (d / "raw.jsonl").read_text().splitlines()]


def test_a_v3_run_records_what_approval_needs_and_reconciles(v3env, fake):
    d, rep, rows = run_dev(v3env)
    m, mt = rep["meta"], rep["metrics"]
    assert (m["schema_version"], m["prompt"]["system_sha256"], m["endpoint"], m["model_ids"], m["provider_name"]) == (3, prompt.PROMPT_SHA256, "loopback_test", "gemini-3.5-flash-lite", "gemini")
    assert m["dataset"]["name"] == "dev_v1" and m["final"] is False and m["evidence_kind"] == "live"
    assert mt["reconciliation"]["ok"] and mt["counts"]["manifest_total"] == 126
    assert "evidence" in mt and sum(mt["evidence"]["states"].values()) == mt["evidence"]["documents"]
    assert "confidence is not used" in mt["review"]["definition"]
    sent = [r for r in fake.requests]
    assert all(r["path"] == "/models/gemini-3.5-flash-lite:generateContent" for r in sent) and len(sent) == sum(1 for r in rows if r["call"] in ("ok", "exception"))


def test_only_documents_whose_every_value_was_verified_are_auto_accepted(v3env):
    d, rep, rows = run_dev(v3env)
    state = {r["id"]: (r.get("v3") or {}).get("state") for r in rows}
    acc = rep["metrics"]["evidence"]["auto_accepted_ids"]
    assert acc and all(state[i] == "extracted" for i in acc), "the fake answers plausibly, so some are accepted, and only verified ones"
    m = runner.manifest.load(runner.ROOT / "data" / "eval" / "manifests" / "dev_v1.json")
    assert metrics.score(m, rows, 0.0)["evidence"]["auto_accepted_ids"] == acc, "tau (model confidence) plays no part on v3"


def test_pictures_are_sent_as_files_and_text_as_the_framed_text_layer(v3env, fake):
    d, rep, rows = run_dev(v3env)
    forms = {r["sent_form"] for r in rows if r.get("sent_form")}
    assert forms <= {"text_layer", "file"} and "text_layer" in forms
    for r in fake.requests:
        parts = r["body"]["contents"][0]["parts"]
        assert prompt.BEGIN in parts[0]["text"] and r["body"]["system_instruction"]["parts"][0]["text"] == prompt.SYSTEM
        assert (len(parts) == 2) == ("(the document is the attached file)" in parts[0]["text"])


def test_a_v3_run_rescores_identically(v3env, monkeypatch):
    d, rep, rows = run_dev(v3env)
    monkeypatch.setattr(runner, "ROOT", runner.ROOT)
    ok, msg = runner.rescore(d)
    assert ok, msg


def test_a_hallucinating_model_is_never_auto_accepted(v3env, fake):
    lie = {"doc_type": "purchase_invoice", "fields": {"document_date": {"text": "01/05/2025", "page": 1, "quote": "Date: 01/05/2025"}, "total": {"text": "£999.99", "page": 1, "quote": "Total £999.99"},
           "counterparty": {"text": "Invented Ltd", "page": 1, "quote": "Invented Ltd"}, "addressed_to": None, "period_start": None, "period_end": None}, "vat_number_present": True,
           "confidence": {"document_date": 1, "total": 1, "counterparty": 1}}
    fake.script = [("reply", json.dumps(lie))] * 200
    d, rep, rows = run_dev(v3env, "dev_v1__v3__liar")
    assert rep["metrics"]["review"]["auto_accepted"] == 0 and rep["metrics"]["review"]["silent_errors"] == 0, "confident, wrong, and caught by the document's own text"


def test_the_report_can_approve_a_config_only_as_a_test_endpoint_config(v3env, env):
    d, rep, rows = run_dev(v3env)
    c = env.conn("mda_service")
    try:
        with pytest.raises(ops.OpsError, match="test endpoint"):
            ops.approve_config(c, provider="gemini", model="gemini-3.5-flash-lite", key_env="GEMINI_API_KEY", supports_pdf=True, supports_images=True,
                               report_path=d / "report.json", approved_by="x")
        out = ops.approve_config(c, provider="gemini", model="gemini-3.5-flash-lite", key_env="GEMINI_API_KEY", supports_pdf=True, supports_images=True,
                                 report_path=d / "report.json", approved_by="test", allow_test_endpoint=True)
    finally: c.close()
    assert out["test_endpoint"] is True and out["eval_run_id"] == rep["meta"]["run_id"]


@pytest.mark.parametrize("provider,why", [("regex_baseline", "offline baselines stay on v2"), ("gemini:gemini-3.5-flash-lite,gemini:gemini-3.5-flash", "no fallback chain"),
                                          ("gemini_backup:gemini-3.5-flash-lite", "not in evals/m1/approved_providers.json"), ("groq:openai/gpt-oss-120b", "not in evals/m1/approved_providers.json"),
                                          ("gemini", "pin an explicit model")])
def test_v3_refuses_what_it_cannot_measure_honestly(v3env, capsys, provider, why):
    rc = cli.main(["run", "--dataset", "data/eval/manifests/dev_v1.json", "--provider", provider, "--confirm-synthetic", "--schema", "v3", "--sleep", "0"])
    assert rc == 2 and why in capsys.readouterr().err
