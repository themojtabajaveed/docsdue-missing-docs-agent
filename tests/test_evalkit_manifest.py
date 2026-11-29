"""Datasets, manifests, input pre-flight and output schema. Offline. Run: make eval-metrics-test"""
import copy, json, pathlib, shutil, sys
import pytest
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent)); sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / "scripts"))
import evalkit_support as S
from evalkit import inputs, manifest, schema
import generate_eval_sets as G

ROOT = S.ROOT
NAMES = ("regression_v1", "dev_v1", "heldout_v1")


@pytest.fixture(scope="module")
def ms(): return {n: manifest.load(ROOT / "data" / "eval" / "manifests" / f"{n}.json") for n in NAMES}


def test_committed_manifests_are_valid_against_the_files_on_disk(ms):
    for n, m in ms.items(): assert manifest.validate(m) == [], n


def test_sizes_the_brief_requires(ms):
    assert len(ms["regression_v1"]["docs"]) == 53                                       # the original set, frozen as regression
    held = ms["heldout_v1"]["docs"]; assert sum(d["expected_outcome"] == "extract" for d in held) >= 200
    assert len(ms["dev_v1"]["docs"]) == 126 and len(held) == 248


def test_splits_are_disjoint_and_frozen(ms):
    assert manifest.check_disjoint(list(ms.values())) == []
    assert manifest.frozen_problems(list(ms.values())) == []
    # the check has teeth: smuggle one held-out document into dev
    bad = copy.deepcopy(ms); bad["dev_v1"]["docs"].append(copy.deepcopy(bad["heldout_v1"]["docs"][0]))
    assert any("shared" in p for p in manifest.check_disjoint(list(bad.values())))
    bad2 = copy.deepcopy(ms); bad2["dev_v1"]["docs"][0]["labels"]["total"] += 1; bad2["dev_v1"]["content_sha256"] = manifest.content_sha256(bad2["dev_v1"]["docs"])
    assert any("FROZEN" in p for p in manifest.frozen_problems(list(bad2.values())))


def test_regression_labels_are_exactly_the_m0_labels(ms):
    old = {d["file"]: d for d in json.loads((ROOT / "data/evalset/labels.json").read_text())["docs"]}
    for d in ms["regression_v1"]["docs"]:
        o = old[d["path"].split("/")[-1]]
        assert {k: d["labels"][k] for k in ("doc_type", "date", "total", "counterparty", "addressed_to", "issue")} == {k: o[k] for k in ("doc_type", "date", "total", "counterparty", "addressed_to", "issue")}
    assert len(old) == len(ms["regression_v1"]["docs"])


@pytest.mark.parametrize("name", ["dev_v1", "heldout_v1"])
def test_required_input_variety_is_present(ms, name):
    docs = ms[name]["docs"]; cats = {d["category"] for d in docs}
    assert cats == set(G.CATS)                                                          # every planned category, incl. wrong year/client, null and ambiguous fields, unsupported
    mod = {d["modality"] for d in docs}; assert {"text", "pdf", "image"} <= mod
    assert {d["mime"] for d in docs if d["modality"] == "image"} == {"image/png", "image/jpeg"}
    assert max(d["pages"] for d in docs if d["modality"] == "pdf") > 1                  # multipage
    assert any(d["category"] == "pdf_scanned" and d["modality"] == "pdf" for d in docs)
    lab = [d["labels"] for d in docs if d["expected_outcome"] == "extract"]
    assert any(l["date"] is None and l["issue"] == "none" for l in lab) and any(l["total"] is None and l["issue"] == "none" for l in lab)
    assert {l["issue"] for l in lab} == set(manifest.ISSUES)
    assert any(d["flags"].get("ambiguous_fields") == ["date"] for d in docs)
    reasons = {d["unsupported_reason"] for d in docs if d["expected_outcome"] == "unsupported"}
    assert {"corrupt_file", "unsupported_type", "encrypted_pdf", "too_many_pages"} <= reasons


def test_ambiguous_and_unverified_labels_are_queued_not_claimed_as_reviewed(ms):
    import csv
    for n, m in ms.items():
        queued = {r["id"]: r for r in csv.DictReader((ROOT / "data/eval/review" / f"{n}_review_queue.csv").open())}
        flagged = {d["id"] for d in m["docs"] if d["review"]["status"] not in ("generator_by_construction", "legacy_by_construction", "reviewer_corrected")}   # a reviewer's correction is reviewed, not queued
        assert set(queued) == flagged
        assert all(r["status"] == "unreviewed" and r["agreed_label"] == "" for r in queued.values())      # nobody has reviewed them; the files say so
        assert all(d["review"]["status"] != "double_reviewed" for d in m["docs"])
    assert all(d["review"]["status"] == "needs_double_review" for d in ms["dev_v1"]["docs"] if d["category"] == "ambiguous_date")


def test_label_consistency_rules_catch_bad_labels(ms):
    m = copy.deepcopy(ms["dev_v1"]); d = next(x for x in m["docs"] if x["category"] == "wrong_year")
    d["labels"]["date"] = "2025-07-01"; m["content_sha256"] = manifest.content_sha256(m["docs"])
    assert any("wrong_year but date" in p for p in manifest.validate(m, check_files=False))
    m = copy.deepcopy(ms["dev_v1"]); d = next(x for x in m["docs"] if x["category"] == "clean"); del d["labels"]["total"]; m["content_sha256"] = manifest.content_sha256(m["docs"])
    assert any("label 'total' missing" in p for p in manifest.validate(m, check_files=False))
    m = copy.deepcopy(ms["dev_v1"]); m["docs"][0]["labels"]["total"] = 1.0
    assert any("content_sha256 does not match" in p for p in manifest.validate(m, check_files=False))      # a label edit without refreezing is detected


def test_file_tampering_is_detected(tmp_path):
    m = S.mini_manifest(tmp_path); assert manifest.validate(m, root=tmp_path) == []
    (tmp_path / "t_text.txt").write_bytes(b"changed"); assert any("sha256 mismatch" in p for p in manifest.validate(m, root=tmp_path))
    (tmp_path / "t_png.png").unlink(); assert any("file missing" in p for p in manifest.validate(m, root=tmp_path))
    m2 = S.mini_manifest(tmp_path / "x"); m2["docs"][5]["unsupported_reason"] = "too_large"; m2["content_sha256"] = manifest.content_sha256(m2["docs"])
    assert any("pre-flight says" in p for p in manifest.validate(m2, root=tmp_path / "x"))


def test_generator_reproduces_labels_text_and_pdf_bytes(ms, tmp_path):
    for key, name in (("dev", "dev_v1"), ("heldout", "heldout_v1")):
        fresh = G.build_split(key, tmp_path); old = ms[name]
        assert len(fresh["docs"]) == len(old["docs"])
        for a, b in zip(fresh["docs"], old["docs"]):
            assert {k: a.get(k) for k in ("id", "path", "category", "expected_outcome", "labels", "flags", "review", "unsupported_reason", "counterparty_printed")} == \
                   {k: b.get(k) for k in ("id", "path", "category", "expected_outcome", "labels", "flags", "review", "unsupported_reason", "counterparty_printed")}
            if a["format"] in ("txt", "pdf", "docx"): assert a["sha256"] == b["sha256"], a["path"]
        fresh["content_sha256"] = manifest.content_sha256(fresh["docs"]); assert manifest.validate(fresh, root=tmp_path) == []


# ---------------------------------------------------------------- input pre-flight
def test_preflight_classifies_by_content_not_extension():
    c = inputs.check_bytes
    assert c(b"").reason == "empty_file"
    assert c(b"\x00" * (inputs.MAX_BYTES + 1)).reason == "too_large"
    assert c(b"x" * (inputs.MAX_TEXT_BYTES + 1)).reason == "too_large"
    assert c(S.zipfile_bytes()).reason == "unsupported_type"
    assert c(b"GIF89a" + b"\x01" * 40).reason == "unsupported_type"
    assert c(b"\x7fELF\x00\x01").reason == "unsupported_type"
    assert c(b"valid \xff\xfe not utf8").reason == "unsupported_type"
    assert c(S.png()[:50]).reason == "corrupt_file" and c(S.jpeg()[:50]).reason == "corrupt_file"
    assert c(b"%PDF-1.4\nnot really a pdf").reason == "corrupt_file"
    assert c(S.pdf(1, S.pdfencrypt.StandardEncryption("u", ownerPassword="o"))).reason == "encrypted_pdf"
    assert c(S.pdf(1, S.pdfencrypt.StandardEncryption("", ownerPassword="o"))).reason == "encrypted_pdf"      # opens with an empty password; still refused
    assert c(S.pdf(inputs.MAX_PDF_PAGES + 1)).reason == "too_many_pages"
    ok = c(S.pdf(inputs.MAX_PDF_PAGES)); assert ok.ok and ok.pages == 20 and ok.mime == "application/pdf"
    assert (c(S.png()).mime, c(S.jpeg()).mime, c(b"hello\n").modality) == ("image/png", "image/jpeg", "text")


def test_preflight_ignores_the_file_extension(tmp_path):
    f = tmp_path / "invoice.pdf"; f.write_bytes(S.zipfile_bytes()); assert inputs.check_file(f).reason == "unsupported_type"       # a zip named .pdf
    g = tmp_path / "note.txt"; g.write_bytes(S.png()); assert inputs.check_file(g).mime == "image/png"                                 # a PNG named .txt
    h = tmp_path / "big.bin"; h.write_bytes(b"\x00"); assert inputs.check_file(h).reason == "unsupported_type"


# ---------------------------------------------------------------- strict schema
GOOD = {"doc_type": "sales_invoice", "date": "2025-06-01", "total": 10.5, "counterparty": "A", "addressed_to": None, "vat_number_present": False, "confidence": {"date": 1}}


@pytest.mark.parametrize("change,err", [
    ({}, None), ({"date": None, "total": None, "counterparty": None}, None),
    ({"date": "01/06/2025"}, "schema_invalid"), ({"date": "2025-02-30"}, "schema_invalid"), ({"total": "10.5"}, "schema_invalid"), ({"total": True}, "schema_invalid"),
    ({"total": float("nan")}, "schema_invalid"), ({"total": 1e12}, "schema_invalid"), ({"doc_type": "invoice"}, "schema_invalid"), ({"doc_type": None}, "schema_invalid"),
    ({"counterparty": "x" * 201}, "schema_invalid"), ({"counterparty": 5}, "schema_invalid"), ({"vat_number_present": "yes"}, "schema_invalid"),
    ({"confidence": {"date": 1.5}}, "schema_invalid"), ({"confidence": [0.9]}, "schema_invalid"),
])
def test_schema_accepts_good_and_rejects_bad_replies(change, err):
    p = schema.parse_reply(json.dumps(GOOD | change, allow_nan=True)); assert p.error == err
    assert (p.value is None) == (err is not None)


def test_schema_rejects_non_json_and_missing_keys():
    for raw, err in (("{nope", "malformed_json"), ("", "malformed_json"), (None, "malformed_json"), ("[]", "not_an_object"), ("3", "not_an_object"), ('"x"', "not_an_object"), ("{}", "schema_invalid")):
        assert schema.parse_reply(raw).error == err, raw


def test_reviewed_label_corrections_are_recorded_on_the_document_and_the_manifest(ms):
    dev = ms["dev_v1"]; by = {d["id"]: d for d in dev["docs"]}
    assert dev["manifest_version"] == 2 and [c["id"] for c in dev["label_changes"][0]["changes"]] == ["dev-111", "dev-113"]
    for i, name in (("dev-111", "Luigi's Corner"), ("dev-113", "Odeon Riverside")):
        d = by[i]
        assert d["labels"]["counterparty"] == name and d["labels"]["doc_type"] == "other" and d["labels"]["issue"] == "not_a_business_doc"
        assert d["review"]["status"] == "reviewer_corrected" and d["review"]["previous"] == {"counterparty": None}
        assert "counterparty" not in d["flags"]["null_fields"]
    held = {d["id"]: d for d in ms["heldout_v1"]["docs"]}
    assert ms["heldout_v1"]["manifest_version"] == 2 and [c["id"] for c in ms["heldout_v1"]["label_changes"][0]["changes"]] == ["heldout-219"]
    assert held["heldout-219"]["labels"]["counterparty"] == "Anatolia Grill" and held["heldout-219"]["review"]["status"] == "reviewer_corrected"
    assert held["heldout-221"]["labels"]["counterparty"] is None, "a property is not a business"
    assert [d["id"] for d in ms["heldout_v1"]["docs"] if d["review"]["status"] == "reviewer_corrected"] == ["heldout-219"]
    assert all(d["review"]["status"] != "reviewer_corrected" for d in ms["regression_v1"]["docs"]), "no decision covers the regression set"


@pytest.mark.parametrize("name,sha", [("dev_v1", "7a159017f7ddee2c"), ("heldout_v1", "fd7b2c7ad7232c78")])
def test_the_manifest_a_run_was_made_on_is_archived_byte_for_byte(name, sha):
    m = manifest.load(ROOT / f"data/eval/manifests/history/{name}@{sha}.json")
    assert m["manifest_version"] == 1 and m["content_sha256"].startswith(sha) and manifest.content_sha256(m["docs"]) == m["content_sha256"]
    assert manifest.validate(m) == []


def test_a_run_is_rescored_against_the_labels_it_was_made_on_and_never_silently_against_others(tmp_path):
    from evalkit import runner
    run = ROOT / "evals/m4/runs/dev_v1__v3__gemini-gemini-3.5-flash-lite__20261012T130040Z"
    ok, msg = runner.rescore(run); assert ok and msg.startswith("IDENTICAL"), msg
    # with the archive gone there is nothing honest to score against: refuse rather than score on the corrected labels
    root = tmp_path / "repo"
    for rel in ("data/eval/manifests/dev_v1.json", "evals/m4/runs/" + run.name + "/run.json", "evals/m4/runs/" + run.name + "/report.json", "evals/m4/runs/" + run.name + "/raw.jsonl"):
        (root / rel).parent.mkdir(parents=True, exist_ok=True); shutil.copy(ROOT / rel, root / rel)
    ok, msg = runner.rescore(root / "evals/m4/runs" / run.name, root=root)
    assert not ok and "no archived manifest" in msg
    # an archive whose content does not match its name is not accepted either
    h = root / "data/eval/manifests/history"; h.mkdir(parents=True)
    fake = manifest.load(ROOT / "data/eval/manifests/dev_v1.json"); (h / "dev_v1@7a159017f7ddee2c.json").write_text(json.dumps(fake))
    ok, msg = runner.rescore(root / "evals/m4/runs" / run.name, root=root)
    assert not ok and "no archived manifest" in msg
