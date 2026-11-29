"""Metric correctness on hand-calculated cases, failure accounting under injected faults, and the run guards (ledger, live, tau).
Offline: no network, no keys. Run: make eval-metrics-test"""
import json, pathlib, sys
import httpx, pytest
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
from evalkit_support import *            # noqa: F401,F403  (builders)
import evalkit_support as S
from evalkit import ledger, manifest, metrics, runner
from evalkit.oracle import Oracle
import providers


# ---------------------------------------------------------------- hand-calculated confusion matrices
def hand_case():
    L = S.lab
    docs, rows = [], []
    def add(did, labels, expected="extract", reason=None, printed=None, category="c"):
        d = dict(id=did, path=did, sha256="0" * 63 + str(len(docs) % 10), bytes=1, category=category, expected_outcome=expected, review={"status": "x"}, flags={})
        if expected == "extract": d["labels"] = labels
        else: d["unsupported_reason"] = reason
        if printed: d["counterparty_printed"] = printed
        docs.append(d)
    def ok(did, pred, lat=None, usage=None): rows.append(dict(id=did, call="ok", raw_reply=json.dumps(pred), latency_ms=lat, usage=usage, sent_sha256=None))
    junk = L("other", None, None, None, None, "not_a_business_doc")
    add("d1", L()); ok("d1", S.reply(L()), 100, dict(input_tokens=10, output_tokens=5))
    add("d2", L(), printed="Acme (5YN)"); ok("d2", S.reply(L(), date="2025-05-02", counterparty="Acme (5YN)"), 200, dict(input_tokens=20, output_tokens=5))
    add("d3", L(date=None)); ok("d3", S.reply(L(date=None), date="2025-06-01", confidence={k: 0.9 for k in ("doc_type", "date", "total", "counterparty")}), 300)      # confidently invents a date
    add("d4", L(total=50.0)); ok("d4", S.reply(L(total=50.0), total=None), 400)
    add("d5", L(date="2023-01-01", issue="wrong_year")); ok("d5", S.reply(L(date="2023-01-01")))
    add("d6", L(to="Other Ltd (SYNTHETIC)", issue="wrong_client")); ok("d6", S.reply(L(), addressed_to=S.CLIENT))     # model reads the wrong name as the client
    add("d7", junk); ok("d7", S.reply(junk))
    add("d8", junk); ok("d8", S.reply(junk, doc_type="sales_invoice", date="2025-06-01", total=5, counterparty="X", confidence={k: 0.9 for k in ("doc_type", "date", "total", "counterparty")}))
    add("d9", L()); rows.append(dict(id="d9", call="exception", error={"class": "timeout", "message": "slow"}, latency_ms=5000, usage=None))
    add("d10", L()); rows.append(dict(id="d10", call="ok", raw_reply="{not json", latency_ms=None))
    add("d11", None, "unsupported", "empty_file"); rows.append(dict(id="d11", call="preflight_refused", preflight=dict(ok=False, reason="empty_file")))
    add("d12", None, "unsupported", "encrypted_pdf"); rows.append(dict(id="d12", call="preflight_refused", preflight=dict(ok=False, reason="corrupt_file")))
    add("d13", L()); ok("d13", dict(S.reply(L()), total="12"))
    add("d14", L()); rows.append(dict(id="d14", call="provider_cannot_take_input", error={"class": "provider_cannot_take_input", "message": "no pdf"}))
    m = dict(client=S.CLIENT, period=S.PERIOD, docs=docs)
    return m, rows


def test_hand_calculated_field_outcomes_and_accounting():
    m, rows = hand_case(); r = metrics.score(m, rows, tau=0.6)
    c = r["counts"]
    assert (c["manifest_total"], c["expected_extract"], c["expected_unsupported"]) == (14, 12, 2)
    assert (c["processed"], c["failed"], c["unsupported"]) == (8, 4, 2) and c["processed"] + c["failed"] + c["unsupported"] == 14
    assert c["reasons"] == {"failed": {"timeout": 1, "malformed_json": 1, "schema_invalid": 1, "provider_cannot_take_input": 1}, "unsupported": {"empty_file": 1, "corrupt_file": 1}}
    assert (c["expected_unsupported_handled_correctly"], c["expected_unsupported_not_refused_or_wrong_reason"]) == (1, 1)    # d12: refused, but for a different reason than planted
    assert r["reconciliation"]["ok"] and r["processing_coverage"]["rate"] == round(8 / 12, 4)
    f = r["fields"]
    assert f["doc_type"]["counts"] == dict(correct_value=7, wrong_value=1, hallucinated=0, missed=0, correct_null=0, no_prediction=4)
    assert f["date"]["counts"] == dict(correct_value=4, wrong_value=1, hallucinated=2, missed=0, correct_null=1, no_prediction=4)
    assert f["total"]["counts"] == dict(correct_value=5, wrong_value=0, hallucinated=1, missed=1, correct_null=1, no_prediction=4)
    assert f["counterparty"]["counts"] == dict(correct_value=5, wrong_value=1, hallucinated=1, missed=0, correct_null=1, no_prediction=4)
    assert f["counterparty_as_printed"]["counts"] == dict(correct_value=6, wrong_value=0, hallucinated=1, missed=0, correct_null=1, no_prediction=4)
    assert (f["date"]["correct"], f["date"]["end_to_end"], f["date"]["conditional"]) == (5, round(5 / 12, 4), round(5 / 8, 4))
    assert (f["counterparty"]["correct"], f["counterparty_as_printed"]["correct"]) == (6, 7)
    assert f["date"]["n_truth_null"] == 3 and f["date"]["hallucination_rate_conditional"] == round(2 / 3, 4)      # d3, d7, d8 have null truth and were answered
    a = r["all_fields"]; assert (a["correct"], a["end_to_end"], a["conditional"]) == (4, round(4 / 12, 4), 0.5)


def test_hand_calculated_issue_confusion_precision_recall():
    m, rows = hand_case(); i = metrics.score(m, rows)["issues"]
    assert i["confusion"] == {"none": dict(none=4, wrong_year=0, wrong_client=0, not_a_business_doc=0, no_prediction=4),
                              "wrong_year": dict(none=0, wrong_year=1, wrong_client=0, not_a_business_doc=0, no_prediction=0),
                              "wrong_client": dict(none=1, wrong_year=0, wrong_client=0, not_a_business_doc=0, no_prediction=0),
                              "not_a_business_doc": dict(none=1, wrong_year=0, wrong_client=0, not_a_business_doc=1, no_prediction=0)}
    p = i["per_class"]
    assert (p["none"]["tp"], p["none"]["predicted"], p["none"]["truth"], p["none"]["precision"], p["none"]["recall_end_to_end"], p["none"]["recall_conditional"]) == (4, 6, 8, round(4 / 6, 4), 0.5, 1.0)
    assert (p["wrong_year"]["precision"], p["wrong_year"]["recall_end_to_end"]) == (1.0, 1.0)
    assert (p["wrong_client"]["precision"], p["wrong_client"]["recall_end_to_end"]) == (None, 0.0)       # nothing predicted: precision is undefined, not 0 and not 1
    assert (p["not_a_business_doc"]["precision"], p["not_a_business_doc"]["recall_end_to_end"], p["not_a_business_doc"]["recall_conditional"]) == (1.0, 0.5, 0.5)
    assert i["issue_missed_as_none"] == dict(count=2, of=4, rate=0.5, note=i["issue_missed_as_none"]["note"])
    assert (i["false_alarm"]["count"], i["false_alarm"]["of"]) == (0, 4)
    assert (i["accuracy_conditional"], i["accuracy_end_to_end"]) == (0.75, 0.5)


def test_hand_calculated_review_silent_errors_latency_cost():
    m, rows = hand_case(); r = metrics.score(m, rows, tau=0.6)
    rv = r["review"]
    assert (rv["auto_accepted"], rv["needs_review"], rv["review_rate"]) == (5, 9, round(9 / 14, 4))        # d1 d2 d3 d6 d8 let through
    assert (rv["silent_errors"], rv["silent_error_rate_of_auto_accepted"], rv["silent_error_rate_of_all"]) == (4, 0.8, round(4 / 14, 4))
    assert r["silent_error_ids"] == ["d2", "d3", "d6", "d8"]
    assert metrics.score(m, rows, tau=0.95)["review"]["auto_accepted"] == 0                                 # confidences are 0.9: a higher floor accepts nothing
    lt = r["latency"]; assert (lt["n"], lt["p50_ms"], lt["p95_ms"], lt["max_ms"], lt["mean_ms"]) == (5, 300, 5000, 5000, 1200.0)
    t = r["tokens_and_cost"]; assert (t["calls"], t["calls_with_usage"], t["input_tokens"], t["output_tokens"], t["usd"], t["complete"]) == (5, 2, 30, 10, None, False)
    priced = metrics.score(m, rows, prices=dict(input_per_mtok_usd=1.0, output_per_mtok_usd=2.0))["tokens_and_cost"]
    assert priced["usd"] == pytest.approx(30 / 1e6 + 20 / 1e6) and "INCOMPLETE" in priced["note"]
    assert {e["id"] for e in r["failures"]} == {"d9", "d10", "d11", "d12", "d13", "d14"}                      # every failure and refusal stays visible
    assert {(e["id"], e["field"]) for e in r["field_errors"]} >= {("d2", "date"), ("d3", "date"), ("d4", "total"), ("d8", "doc_type")}


def test_percentile_wilson_and_zero_denominators():
    assert metrics.percentile([], 50) is None and metrics.percentile([7], 95) == 7 and metrics.percentile([1, 2, 3, 4], 50) == 2 and metrics.percentile([1, 2, 3, 4], 95) == 4
    assert metrics.wilson(0, 0) is None and metrics.rate(0, 0) is None
    lo, hi = metrics.wilson(8, 10); assert (round(lo, 3), round(hi, 3)) == (0.490, 0.943)
    assert metrics.wilson(0, 10)[0] == 0.0 and metrics.wilson(10, 10)[1] == 1.0
    empty = metrics.score(dict(client=S.CLIENT, period=S.PERIOD, docs=[]), [])
    assert empty["counts"]["manifest_total"] == 0 and empty["processing_coverage"]["rate"] is None and empty["all_fields"]["end_to_end"] is None


def test_reconciliation_catches_missing_duplicate_unknown_rows_and_wrong_bytes():
    m, rows = hand_case()
    r = metrics.score(m, [x for x in rows if x["id"] != "d4"])
    assert not r["reconciliation"]["ok"] and any("no result row for d4" in p for p in r["reconciliation"]["problems"])
    assert r["counts"]["failed"] == 5 and r["counts"]["manifest_total"] == 14 and r["counts"]["reasons"]["failed"]["no_result_row"] == 1       # still reconciles: the gap is a visible failure
    dup = metrics.score(m, rows + [rows[0]], prices=dict(input_per_mtok_usd=1.0, output_per_mtok_usd=2.0)); base = metrics.score(m, rows, prices=dict(input_per_mtok_usd=1.0, output_per_mtok_usd=2.0))
    assert any("duplicate" in p for p in dup["reconciliation"]["problems"])
    assert dup["latency"] == base["latency"] and dup["tokens_and_cost"] == base["tokens_and_cost"]                  # a duplicate row (d1: 100 ms, 15 tokens) adds no latency sample, tokens or cost
    assert any("not in the manifest" in p for p in metrics.score(m, rows + [dict(id="zzz", call="ok", raw_reply="{}")])["reconciliation"]["problems"])
    bad = [dict(x, sent_sha256="f" * 64) if x["id"] == "d1" else x for x in rows]
    assert any("bytes handed to the provider" in p for p in metrics.score(m, bad)["reconciliation"]["problems"])


# ---------------------------------------------------------------- fault injection through the real runner
@pytest.fixture
def mini(tmp_path):
    return S.mini_manifest(tmp_path), tmp_path


def run_with(mini, provider, tmp_path, name="r", split_final=False, **kw):
    m, root = mini
    return runner.run(m, "mini.json", provider, kw.pop("spec", "scripted"), kw.pop("kind", "harness_selftest_oracle"), name, out_dir=tmp_path / "runs", root=root, tau=0.6, tau_source="test", ledger_path=tmp_path / "ledger.json", **kw)


def good(text, image, mime): return json.dumps(S.reply(S.lab()))


@pytest.mark.parametrize("fn,reason", [
    (lambda t, i, m: (_ for _ in ()).throw(httpx.ReadTimeout("slow")), "timeout"),
    (lambda t, i, m: _raise_wrapped(), "timeout"),
    (lambda t, i, m: (_ for _ in ()).throw(providers.ProviderError(500, "HTTP 500")), "http_error"),
    (lambda t, i, m: (_ for _ in ()).throw(providers.ProviderUnavailable("quota exhausted")), "provider_unavailable"),
    (lambda t, i, m: (_ for _ in ()).throw(httpx.ConnectError("no route")), "network_error"),
    (lambda t, i, m: (_ for _ in ()).throw(ValueError("odd")), "other"),
    (lambda t, i, m: "{not json", "malformed_json"),
    (lambda t, i, m: "[1, 2]", "not_an_object"),
    (lambda t, i, m: json.dumps(dict(S.reply(S.lab()), total="12")), "schema_invalid"),
    (lambda t, i, m: json.dumps(dict(S.reply(S.lab()), date="2025-13-45")), "schema_invalid"),
    (lambda t, i, m: json.dumps(dict(S.reply(S.lab()), doc_type="invoice")), "schema_invalid"),
    (lambda t, i, m: json.dumps({"doc_type": "sales_invoice"}), "schema_invalid"),
    (lambda t, i, m: None, "non_text_reply"),
])
def test_every_injected_fault_becomes_a_counted_failure_never_a_skip(mini, tmp_path, fn, reason):
    prov = S.Scripted(fn); rep = run_with(mini, prov, tmp_path)["metrics"]; c = rep["counts"]
    assert rep["reconciliation"]["ok"], rep["reconciliation"]
    assert (c["processed"], c["failed"], c["unsupported"]) == (0, 5, 5) and c["manifest_total"] == 10             # 5 extractable docs all failed, 5 refused, none dropped
    assert c["reasons"]["failed"] == {reason: 5} and c["reasons"]["unsupported"] == {"empty_file": 1, "corrupt_file": 1, "unsupported_type": 1, "encrypted_pdf": 1, "too_many_pages": 1}
    assert rep["processing_coverage"]["rate"] == 0.0 and rep["all_fields"]["end_to_end"] == 0.0                    # failures count against the system
    assert rep["review"]["review_rate"] == 1.0 and len(rep["failures"]) == 10


def _raise_wrapped():
    try: raise TimeoutError("socket")
    except TimeoutError as e: raise RuntimeError("all upstream calls failed") from e


def test_unsupported_formats_are_refused_before_any_provider_call_with_the_planted_reason(mini, tmp_path):
    prov = S.Scripted(good); rep = run_with(mini, prov, tmp_path)["metrics"]
    assert len(prov.calls) == 5                                                  # only the five extractable files were sent
    assert rep["counts"]["expected_unsupported_handled_correctly"] == 5 and rep["counts"]["expected_unsupported_not_refused_or_wrong_reason"] == 0
    rows = [json.loads(l) for l in (tmp_path / "runs" / "r" / "raw.jsonl").read_text().splitlines()]
    assert all(r["call"] == "preflight_refused" and r["sent_sha256"] is None and r["latency_ms"] is None for r in rows if r["id"].startswith("u-"))


def test_provider_without_pdf_or_image_support_fails_those_documents_visibly(mini, tmp_path):
    class TextOnly(S.Scripted):
        supports_images = supports_pdf = False
        def supports_mime(self, mime): return mime is None
    prov = TextOnly(good); rep = run_with(mini, prov, tmp_path)["metrics"]
    assert all(img is None and mime is None for _, img, mime in prov.calls) and len(prov.calls) == 2                  # only the two text docs were attempted
    assert rep["counts"]["reasons"]["failed"] == {"provider_cannot_take_input": 3} and rep["counts"]["processed"] == 2
    assert rep["reconciliation"]["ok"]


def test_credentials_in_error_text_never_reach_disk(mini, tmp_path, monkeypatch):
    monkeypatch.setenv("FAKE_API_KEY", "super-secret-value-123")
    # An obviously fake key in Google's key shape, built at run time so that no key-format literal sits in the source:
    # the redactor in src/evalkit/runner.py has a rule for this shape, and this test proves it is applied.
    FAKE_GOOGLE_KEY = "AIza" + "Sy" + "0" * 33
    prov = S.Scripted(lambda t, i, m: (_ for _ in ()).throw(RuntimeError("POST https://x/y?key=" + FAKE_GOOGLE_KEY + " failed with super-secret-value-123 Bearer abc.def")))
    run_with(mini, prov, tmp_path)
    blob = "".join(p.read_text() for p in (tmp_path / "runs" / "r").iterdir())
    assert "super-secret-value-123" not in blob and "AIzaSy" not in blob and "abc.def" not in blob and "[REDACTED]" in blob


# ---------------------------------------------------------------- bytes really reach the adapter
def test_exact_bytes_reach_the_adapter_for_text_png_jpeg_and_pdf(mini, tmp_path):
    m, root = mini; prov = S.Scripted(good); run_with(mini, prov, tmp_path)
    sent = {manifest.sha256_bytes(img if img is not None else t.encode()): mime for t, img, mime in prov.calls}
    want = {d["sha256"]: d["mime"] for d in m["docs"] if d["expected_outcome"] == "extract"}
    assert set(sent) == set(want)
    for sha, mime in want.items(): assert sent[sha] == (None if mime == "text/plain" else mime)               # text goes as text; image/png, image/jpeg, application/pdf go as inline bytes
    rows = [json.loads(l) for l in (tmp_path / "runs" / "r" / "raw.jsonl").read_text().splitlines()]
    assert {r["sent_sha256"] for r in rows if r["sent_sha256"]} == set(want)


def test_gemini_adapter_puts_the_pdf_and_png_bytes_on_the_wire(mini, monkeypatch):
    m, root = mini; monkeypatch.setenv("GEMINI_API_KEY", "test-key-not-real"); posted = []
    class R:
        status_code = 200; text = "{}"
        def json(self): return {"candidates": [{"content": {"parts": [{"text": json.dumps(S.reply(S.lab()))}]}}], "usageMetadata": {"promptTokenCount": 7, "candidatesTokenCount": 3}}
    monkeypatch.setattr(providers.httpx, "post", lambda url, **kw: (posted.append((url, kw)), R())[1])
    g = providers.Gemini(model="gemini-test-model"); assert g.supports_mime("application/pdf") and g.supports_mime("image/png")
    for d in m["docs"]:
        if d["modality"] in ("pdf", "image"): runner.run_one(d, g, root)
    import base64
    seen = {}
    for url, kw in posted:
        part = kw["json"]["contents"][0]["parts"][-1]["inline_data"]; seen[manifest.sha256_bytes(base64.b64decode(part["data"]))] = part["mime_type"]
        assert "gemini-test-model" in url
    want = {d["sha256"]: d["mime"] for d in m["docs"] if d["modality"] in ("pdf", "image")}
    assert seen == want and set(want.values()) == {"image/png", "image/jpeg", "application/pdf"}
    assert g.last_usage == dict(input_tokens=7, output_tokens=3)


def test_pdf_is_not_sent_to_a_provider_that_cannot_read_pdf(mini, tmp_path):
    class Vision(S.Scripted):
        supports_pdf = False
        def supports_mime(self, mime): return mime is None or mime.startswith("image/")
    prov = Vision(good); run_with(mini, prov, tmp_path)
    assert all(mime != "application/pdf" for _, _, mime in prov.calls) and {mime for _, _, mime in prov.calls} == {None, "image/png", "image/jpeg"}


def test_oracle_scores_100_percent_only_if_every_byte_arrived(mini, tmp_path):
    m, _ = mini; rep = run_with(mini, Oracle(m), tmp_path)["metrics"]
    assert rep["all_fields"]["end_to_end"] == 1.0 and rep["processing_coverage"]["rate"] == 1.0
    tampered = Oracle(m); tampered.by_sha = {("0" * 64): d for d in tampered.by_sha.values()}              # nothing the harness sends will match
    rep2 = run_with(mini, tampered, tmp_path, name="r2")["metrics"]
    assert rep2["counts"]["processed"] == 0 and rep2["counts"]["failed"] == 5


# ---------------------------------------------------------------- guards: held-out ledger, live runs, thresholds, rescoring
def test_heldout_runs_need_final_and_are_ledgered_once(tmp_path):
    root = tmp_path / "d"; root.mkdir(); m = S.mini_manifest(root, "heldout"); led = tmp_path / "ledger.json"
    def go(rid, **kw): return runner.run(m, "m.json", Oracle(m), "oracle", kw.pop("kind", "harness_selftest_oracle"), rid, out_dir=tmp_path / "runs", root=root, final=True, ledger_path=led, **kw)
    with pytest.raises(SystemExit, match="only with --final"): runner.run(m, "m.json", Oracle(m), "oracle", "x", "no_final", out_dir=tmp_path / "runs", root=root, tau=0.6, tau_source="t", final=False, ledger_path=led)
    with pytest.raises(SystemExit, match="cannot be set on a held-out run"): go("tuned", tau=0.5, tau_source="cli")
    go("f1"); e = ledger.load(led); assert len(e) == 1 and e[0]["content_sha256"] == m["content_sha256"] and e[0]["repeat_of"] == []
    go("f2")                                                                                                  # deterministic offline repeats are allowed and still recorded
    assert len(ledger.load(led)) == 2 and ledger.load(led)[1]["repeat_of"] == ["f1"]
    live = ledger.entry("L1", m["content_sha256"], "gemini:x", "x", runner.PROMPT_SHA256, "live", None, [], {}); ledger.record(led, live)
    with pytest.raises(SystemExit, match="already scored"): ledger.check(led, m["content_sha256"], "gemini:x", runner.PROMPT_SHA256, None, False)
    assert ledger.check(led, m["content_sha256"], "gemini:x", runner.PROMPT_SHA256, "network error mid-run", False)[0]["run_id"] == "L1"
    dev = S.mini_manifest(tmp_path / "dev", "dev")
    with pytest.raises(SystemExit, match="only for the held-out"): runner.run(dev, "d.json", Oracle(dev), "oracle", "x", "dev_final", out_dir=tmp_path / "runs", root=tmp_path / "dev", final=True, ledger_path=led)


def test_live_runs_need_confirmation_pinned_model_and_an_approved_provider(tmp_path):
    ok = tmp_path / "approved.json"; ok.write_text(json.dumps({"approved_for_synthetic_eval": ["gemini"]}))
    chk = lambda spec, confirm=True: runner.check_provider_spec(spec, confirm, ok)
    assert chk("regex_baseline", False) == "offline_baseline_not_ai" and chk("oracle", False) == "harness_selftest_oracle"
    assert chk("gemini:gemini-pinned-1") == "live"
    with pytest.raises(SystemExit, match="confirm-synthetic"): chk("gemini:gemini-pinned-1", False)
    with pytest.raises(SystemExit, match="pin an explicit model"): chk("gemini")                          # no silent auto-selection
    with pytest.raises(SystemExit, match="not in evals/m1/approved_providers.json"): chk("openai:gpt-x")
    with pytest.raises(SystemExit, match="cannot be mixed"): chk("gemini:a,regex_baseline")
    assert json.loads(runner.APPROVED.read_text())["approved_for_synthetic_eval"] == ["gemini"]   # committed allowlist: free-tier Gemini, one account (gemini_backup removed 12 Oct)
    with pytest.raises(SystemExit, match="not in evals/m1/approved_providers.json"): chk("gemini_backup:gemini-3.5-flash-lite")
    from evalkit import cli
    with pytest.raises(SystemExit) as e: cli.main(["run", "--dataset", "x.json"])                         # there is no default provider
    assert e.value.code == 2


def test_missing_credential_is_reported_by_name_not_value(monkeypatch, mini):
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    with pytest.raises(SystemExit, match="GEMINI_API_KEY is not set"): runner.build_provider("gemini:some-model", mini[0])


def test_threshold_file_cannot_be_tuned_on_heldout(tmp_path):
    f = tmp_path / "t.json"
    f.write_text(json.dumps({"status": "set_on_dev", "chosen_on": "heldout_v1", "auto_accept_min_confidence": 0.8}))
    with pytest.raises(SystemExit, match="dev_v1"): runner.load_thresholds(f)
    f.write_text(json.dumps({"status": "set_on_dev", "chosen_on": "dev_v1", "auto_accept_min_confidence": 0.8}))
    assert runner.load_thresholds(f) == (0.8, "set_on_dev_v1")
    assert runner.load_thresholds(runner.THRESHOLDS) == (0.6, "provisional_default_unset")                    # committed state: not tuned


def test_rescore_reproduces_the_report_and_detects_tampering(tmp_path):
    m = manifest.load(runner.ROOT / "data/eval/manifests/regression_v1.json")
    runner.run(m, "data/eval/manifests/regression_v1.json", providers.RegexBaseline(), "regex_baseline", "offline_baseline_not_ai", "rr", out_dir=tmp_path / "runs", tau=0.6, tau_source="t", ledger_path=tmp_path / "l.json")
    ok, msg = runner.rescore(tmp_path / "runs" / "rr"); assert ok, msg
    raw = tmp_path / "runs" / "rr" / "raw.jsonl"; lines = raw.read_text().splitlines()
    row = json.loads(lines[0]); row["raw_reply"] = row["raw_reply"].replace("sales_invoice", "purchase_invoice"); lines[0] = json.dumps(row, sort_keys=True, ensure_ascii=False)
    raw.write_text("\n".join(lines) + "\n"); ok, msg = runner.rescore(tmp_path / "runs" / "rr")
    assert not ok and "DIFFERENT" in msg


# ---------------------------------------------------------------- live runs: frozen manifests only, committed locations only
@pytest.fixture
def frozen_dir(tmp_path, monkeypatch):
    """A stand-in data/eval/manifests with the real dev manifest and a FROZEN.json that pins it."""
    d = tmp_path / "manifests"; d.mkdir()
    real = runner.ROOT / "data/eval/manifests"
    for f in ("dev_v1.json", "FROZEN.json"): (d / f).write_text((real / f).read_text())
    monkeypatch.setattr(manifest, "MANIFEST_DIR", d)
    return d


def test_live_check_accepts_only_frozen_manifests(frozen_dir, tmp_path):
    m = manifest.load(frozen_dir / "dev_v1.json")
    runner.check_live_dataset(m, frozen_dir / "dev_v1.json")                                                  # the genuine frozen manifest passes
    with pytest.raises(SystemExit, match="accept only manifests under"): runner.check_live_dataset(m, tmp_path / "dev_v1.json")        # right content, wrong place
    other = S.mini_manifest(tmp_path / "x"); (frozen_dir / "mini_dev.json").write_text(json.dumps(other))
    with pytest.raises(SystemExit, match="not a frozen manifest"): runner.check_live_dataset(other, frozen_dir / "mini_dev.json")   # "synthetic": true is not enough
    edited = json.loads(json.dumps(m)); edited["docs"][0]["labels"]["total"] += 1; (frozen_dir / "dev_v1.json").write_text(json.dumps(edited))
    with pytest.raises(SystemExit, match="does not match its frozen content hash"): runner.check_live_dataset(edited, frozen_dir / "dev_v1.json")   # edited labels, stale hash
    edited["content_sha256"] = manifest.content_sha256(edited["docs"])
    with pytest.raises(SystemExit, match="does not match its frozen content hash"): runner.check_live_dataset(edited, frozen_dir / "dev_v1.json")   # edited and re-hashed
    renamed = json.loads(json.dumps(m)); renamed["name"] = "dev_v2"
    with pytest.raises(SystemExit, match="not a frozen manifest"): runner.check_live_dataset(renamed, frozen_dir / "dev_v1.json")
    (frozen_dir / "dev_v1.json").write_text(json.dumps(m)); esc = json.loads(json.dumps(m)); esc["docs"][0]["path"] = "../../etc/hostname"
    esc["content_sha256"] = manifest.content_sha256(esc["docs"]); (frozen_dir / "FROZEN.json").write_text(json.dumps({"content_sha256": {"dev_v1": esc["content_sha256"]}}))
    with pytest.raises(SystemExit, match="leaves data/"): runner.check_live_dataset(esc, frozen_dir / "dev_v1.json")             # even a pinned manifest cannot point outside data/


def test_cli_refuses_an_unfrozen_manifest_before_touching_any_provider(tmp_path, monkeypatch, capsys):
    from evalkit import cli
    m = S.mini_manifest(tmp_path); path = tmp_path / "mine.json"; path.write_text(json.dumps(m))
    monkeypatch.setenv("GEMINI_API_KEY", "test-key-not-real")
    monkeypatch.setattr(providers, "get_chain", lambda spec: (_ for _ in ()).throw(AssertionError("a provider was constructed for an unfrozen manifest")))
    rc = cli.main(["run", "--dataset", str(path), "--provider", "gemini:pinned-model", "--confirm-synthetic"])
    assert rc == 2 and "accept only manifests under" in capsys.readouterr().err


def test_live_runs_ignore_out_dir_and_ledger_overrides(tmp_path, monkeypatch, capsys):
    root = tmp_path / "d"; root.mkdir(); m = S.mini_manifest(root, "heldout")
    real_runs, real_led = tmp_path / "real_runs", tmp_path / "real_ledger.json"
    monkeypatch.setattr(runner, "ROOT", root); monkeypatch.setattr(runner, "RUNS", real_runs); monkeypatch.setattr(ledger, "LEDGER", real_led)
    monkeypatch.setattr(runner, "check_live_dataset", lambda m, p: None)                                      # the frozen check has its own tests above
    rep = runner.run(m, "m.json", Oracle(m), "gemini:fake", "live", "L1", out_dir=tmp_path / "elsewhere", ledger_path=tmp_path / "elsewhere.json", final=True)
    assert (real_runs / "L1" / "raw.jsonl").exists() and not (tmp_path / "elsewhere").exists() and not (tmp_path / "elsewhere.json").exists()
    assert [e["run_id"] for e in ledger.load(real_led)] == ["L1"]                                             # the held-out look is in the committed ledger
    err = capsys.readouterr().err; assert "out_dir is ignored for live runs" in err and "ledger_path is ignored for live runs" in err
    with pytest.raises(SystemExit, match="already scored"): runner.run(m, "m.json", Oracle(m), "gemini:fake", "live", "L2", final=True)       # and a second look is refused without a reason
    assert not (real_runs / "L2").exists()


def test_run_ids_must_be_plain_file_names(tmp_path):
    root = tmp_path / "d"; root.mkdir(); m = S.mini_manifest(root)
    for bad in ("../x", "a/b", ".hidden", "", "x" * 200):
        with pytest.raises(SystemExit, match="plain file name"): runner.run(m, "m.json", Oracle(m), "oracle", "harness_selftest_oracle", bad, out_dir=tmp_path / "o", root=root, tau=0.6, tau_source="t")


def test_ambiguous_documents_are_unclear_and_never_auto_completed():
    m, rows = hand_case()
    base = metrics.score(m, rows)["review"]
    assert base["ambiguous_unclear"]["docs"] == 0 and base["silent_errors"] == 4
    m["docs"][0]["flags"] = {"ambiguous_fields": ["date"]}                                                    # d1: perfect answer, auto-accepted, but the document itself is ambiguous
    r = metrics.score(m, rows)
    assert r["review"]["ambiguous_unclear"]["docs"] == 1 and r["review"]["ambiguous_unclear"]["auto_accepted"] == 1
    assert r["review"]["silent_errors"] == 5 and "d1" in r["silent_error_ids"]
    assert r["fields"]["date"]["counts"] == base_counts(metrics.score(*hand_case()), "date")                  # accuracy counts are untouched: only the routing rule changed
    low = [dict(x, raw_reply=json.dumps(S.reply(S.lab(), conf=0.3))) if x["id"] == "d1" else x for x in rows]
    assert "d1" not in metrics.score(m, low)["silent_error_ids"]                                              # routed to a person (low confidence): that is the correct handling


def base_counts(rep, field): return rep["fields"][field]["counts"]
