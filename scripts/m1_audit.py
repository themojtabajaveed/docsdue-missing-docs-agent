"""M1 evidence and verification. Offline: no network, no provider keys.
  regression-offline  manifests valid + frozen; regex baseline on the frozen 53 equals the committed snapshot; oracle self-test reaches 100%
  produce             (re)generate the committed evidence runs under evals/m1/runs (regex baseline and oracle on all three sets; held-out via --final)
  floor-check         committed runs rescore IDENTICALLY from raw.jsonl, and fresh re-execution equals them (held-out uses a throwaway ledger)
  guards              prove the live path refuses unsafe invocations, with transcript
  negative-check      corrupt a throwaway copy seven ways and require each corruption to be detected
  verify              check every M1 deliverable and cross-check docs against code and evidence
Evidence is written to artifacts/milestones/M1/."""
import argparse, hashlib, json, os, pathlib, re, shutil, subprocess, sys, tempfile
import xml.etree.ElementTree as ET
ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
EVID = ROOT / "artifacts" / "milestones" / "M1"
RUNS = ROOT / "evals" / "m1" / "runs"
SNAP = ROOT / "evals" / "m1" / "snapshots" / "regression_v1_regex_baseline.json"
LEGACY = ROOT / "evals" / "m1" / "legacy_eval_hashes.json"
MAN = ROOT / "data" / "eval" / "manifests"
SETS = ("regression_v1", "dev_v1", "heldout_v1")
PROVIDERS = ("regex_baseline", "oracle")
ENV = {**os.environ, "PYTHONPATH": str(ROOT / "src")}
KEYLIKE = re.compile(r"(KEY|TOKEN|SECRET|PASSWORD)")


def sh(args, env=None, cwd=ROOT):
    e = dict(env or ENV); r = subprocess.run(args, cwd=cwd, env=e, capture_output=True, text=True)
    return r.returncode, (r.stdout + r.stderr)


def ek(*a): return sh([sys.executable, "-m", "evalkit", *a])


def run_id(ds, prov): return f"{ds}__{prov}"


def metrics_of(d): return json.loads((pathlib.Path(d) / "report.json").read_text())["metrics"]


def stable(m):
    """Metrics minus wall-clock latency, which is a measurement and differs on every execution. Everything else must reproduce exactly."""
    return {k: v for k, v in json.loads(json.dumps(m, sort_keys=True)).items() if k != "latency"}


def write(name, obj):
    EVID.mkdir(parents=True, exist_ok=True); (EVID / name).write_text(json.dumps(obj, indent=1, sort_keys=True) + "\n")


def cmd_regression_offline(a):
    problems = []
    rc, out = ek("check"); print(out.strip())
    if rc: problems.append("manifest check failed")
    with tempfile.TemporaryDirectory() as t:
        res = {}
        for prov in PROVIDERS:
            rc, out = ek("run", "--dataset", f"data/eval/manifests/regression_v1.json", "--provider", prov, "--out", t, "--run-id", f"reg_{prov}"); print(out.strip())
            if rc: problems.append(f"{prov} run on regression_v1 exited {rc}"); continue
            res[prov] = metrics_of(pathlib.Path(t) / f"reg_{prov}")
        if "regex_baseline" in res:
            if not SNAP.exists(): problems.append(f"no snapshot at {SNAP.relative_to(ROOT)} (run `make evidence-m1`)")
            elif json.loads(SNAP.read_text()) != stable(res["regex_baseline"]): problems.append("regex baseline metrics on the frozen 53 documents differ from the committed snapshot: something in extraction, validation, scoring or the data changed")
        if "oracle" in res:
            o = res["oracle"]
            if o["all_fields"]["end_to_end"] != 1.0 or o["processing_coverage"]["rate"] != 1.0 or not o["reconciliation"]["ok"]: problems.append("oracle self-test on the regression set is not 100%: some documents' bytes did not reach the adapter intact")
        write("regression_offline.json", dict(ok=not problems, problems=problems, kinds={p: dict(all_fields_end_to_end=r["all_fields"]["end_to_end"], coverage=r["processing_coverage"]["rate"], reconciled=r["reconciliation"]["ok"]) for p, r in res.items()},
                                              note="offline evidence: regex baseline (not AI) and oracle (harness self-test). No live provider was called"))
    print("eval-regression-offline:", "PASS" if not problems else "FAIL", *problems, sep="\n  " if problems else " ")
    return 1 if problems else 0


def cmd_produce(a):
    led = ROOT / "evals" / "m1" / "heldout_ledger.json"
    if led.exists():                                   # regenerating offline evidence must never erase a live held-out look
        entries = json.loads(led.read_text())["entries"]; led.write_text(json.dumps({"entries": [e for e in entries if e["kind"] == "live"]}, indent=1, sort_keys=True) + "\n")
    for ds in SETS:                                    # replace only the offline runs made here: a committed LIVE run cannot be reproduced and is never deleted
        for prov in PROVIDERS:
            if (RUNS / run_id(ds, prov)).exists(): shutil.rmtree(RUNS / run_id(ds, prov))
    for ds in SETS:
        for prov in PROVIDERS:
            rc, out = ek("run", "--dataset", f"data/eval/manifests/{ds}.json", "--provider", prov, "--run-id", run_id(ds, prov), *(["--final"] if ds == "heldout_v1" else [])); print(out.strip())
            if rc: return rc
    SNAP.parent.mkdir(parents=True, exist_ok=True)
    SNAP.write_text(json.dumps(stable(metrics_of(RUNS / run_id("regression_v1", "regex_baseline"))), indent=1, sort_keys=True) + "\n")
    LEGACY.write_text(json.dumps({p.name: hashlib.sha256(p.read_bytes()).hexdigest() for p in sorted((ROOT / "evals").glob("*.json"))}, indent=1) + "\n")
    print("wrote evidence runs, snapshot and legacy-eval hashes"); return 0


def cmd_floor_check(a):
    problems, rows = [], []
    for ds in SETS:
        for prov in PROVIDERS:
            rd = RUNS / run_id(ds, prov)
            if not rd.is_dir(): problems.append(f"committed run missing: {rd.relative_to(ROOT)} (run `make evidence-m1`)"); continue
            rc, out = ek("rescore", str(rd.relative_to(ROOT))); ok = rc == 0 and out.startswith("IDENTICAL")
            if not ok: problems.append(f"{rd.name}: rescore from raw.jsonl does not reproduce the stored report: {out.strip()[:200]}")
            with tempfile.TemporaryDirectory() as t:
                rc2, out2 = ek("run", "--dataset", f"data/eval/manifests/{ds}.json", "--provider", prov, "--out", t, "--run-id", "fresh", "--ledger", str(pathlib.Path(t) / "ledger.json"), *(["--final"] if ds == "heldout_v1" else []))
                same = rc2 == 0 and stable(metrics_of(pathlib.Path(t) / "fresh")) == stable(metrics_of(rd))
                if not same: problems.append(f"{rd.name}: a fresh execution does not reproduce the committed metrics ({out2.strip()[-200:]})")
            rows.append(dict(run=rd.name, rescore_identical=ok, fresh_run_identical=same))
    write("floor_check.json", dict(ok=not problems, problems=problems, runs=rows))
    print("floor-check:", "PASS" if not problems else "FAIL", *problems, sep="\n  " if problems else " ")
    return 1 if problems else 0


EXPECT = {'make eval-live without CONFIRM_SYNTHETIC': 'CONFIRM_SYNTHETIC=1', 'make eval-live without PROVIDER': 'no default provider', 'make eval-live without DATASET': 'DATASET=', 'unpinned model (auto-select)': 'pin an explicit model', 'provider not approved by the founder': 'not in evals/m1/approved_providers.json', 'approved + pinned + confirmed, but no credential in the environment': 'GEMINI_API_KEY is not set', 'held-out set without FINAL=1': 'only with --final', 'dev set with FINAL=1': 'only for the held-out', 'tau override on the held-out set': '--tau cannot be set', 'live run on a manifest outside data/eval/manifests that merely declares synthetic:true': 'accept only manifests under'}


def cmd_guards(a):
    clean = {k: v for k, v in os.environ.items() if not KEYLIKE.search(k)}; clean["PYTHONPATH"] = str(ROOT / "src")
    cases = [("make eval-live without CONFIRM_SYNTHETIC", ["make", "-s", "eval-live", "PROVIDER=gemini:pinned-model", "DATASET=data/eval/manifests/dev_v1.json"]),
             ("make eval-live without PROVIDER", ["make", "-s", "eval-live", "DATASET=data/eval/manifests/dev_v1.json", "CONFIRM_SYNTHETIC=1"]),
             ("make eval-live without DATASET", ["make", "-s", "eval-live", "PROVIDER=gemini:pinned-model", "CONFIRM_SYNTHETIC=1"]),
             ("unpinned model (auto-select)", ["make", "-s", "eval-live", "PROVIDER=gemini", "DATASET=data/eval/manifests/dev_v1.json", "CONFIRM_SYNTHETIC=1"]),
             ("provider not approved by the founder", ["make", "-s", "eval-live", "PROVIDER=openai:gpt-x", "DATASET=data/eval/manifests/dev_v1.json", "CONFIRM_SYNTHETIC=1"]),
             ("approved + pinned + confirmed, but no credential in the environment", ["make", "-s", "eval-live", "PROVIDER=gemini:pinned-model", "DATASET=data/eval/manifests/dev_v1.json", "CONFIRM_SYNTHETIC=1"]),
             ("held-out set without FINAL=1", ["make", "-s", "eval-live", "PROVIDER=gemini:pinned-model", "DATASET=data/eval/manifests/heldout_v1.json", "CONFIRM_SYNTHETIC=1"]),
             ("dev set with FINAL=1", ["make", "-s", "eval-live", "PROVIDER=gemini:pinned-model", "DATASET=data/eval/manifests/dev_v1.json", "CONFIRM_SYNTHETIC=1", "FINAL=1"]),
             ("live run on a manifest outside data/eval/manifests that merely declares synthetic:true", ["make", "-s", "eval-live", "PROVIDER=gemini:pinned-model", "DATASET={UNFROZEN}", "CONFIRM_SYNTHETIC=1"]),
             ("tau override on the held-out set", [sys.executable, "-m", "evalkit", "run", "--dataset", "data/eval/manifests/heldout_v1.json", "--provider", "regex_baseline", "--final", "--tau", "0.4", "--out", "/nonexistent-guard-test"])]
    lines, problems = ["Every case below must be REFUSED (non-zero exit) before any document is read or any provider is called.", "Credential-like environment variables were removed from the child environment.", ""], []
    tmp = tempfile.TemporaryDirectory(); unfrozen = pathlib.Path(tmp.name) / "my_manifest.json"
    unfrozen.write_text((MAN / "dev_v1.json").read_text())                      # same content as dev_v1, "synthetic": true, wrong location
    for label, cmd in cases:
        cmd = [c.replace("{UNFROZEN}", str(unfrozen)) for c in cmd]
        r = subprocess.run(cmd, cwd=ROOT, env=clean, capture_output=True, text=True); txt = (r.stdout + r.stderr).strip()
        lines += [f"## {label}", f"$ {' '.join(cmd)}", f"exit status: {r.returncode}", txt[-500:], ""]
        if r.returncode == 0: problems.append(f"NOT refused: {label}")
        elif EXPECT[label] not in txt: problems.append(f"refused for the wrong reason: {label} (expected '{EXPECT[label]}')")
    EVID.mkdir(parents=True, exist_ok=True); (EVID / "live_guard_transcript.txt").write_text("\n".join(lines) + "\n")
    print("guards:", "PASS" if not problems else "FAIL", *problems); return 1 if problems else 0


def cmd_negative_check(a):
    """Corrupt a throwaway copy in seven ways and require the checkers to catch each one (and to pass on the untouched copy)."""
    results, problems = [], []
    with tempfile.TemporaryDirectory() as t:
        dst = pathlib.Path(t) / "repo"
        shutil.copytree(ROOT, dst, ignore=shutil.ignore_patterns(".venv", ".git", "__pycache__", "outputs", "outbox"))
        (dst / "artifacts/milestones/M1/negative_check.json").write_text(json.dumps({"ok": True, "problems": [], "cases": []}))      # stand-in so verify can reach the checks under test
        env = {**ENV, "PYTHONPATH": str(dst / "src")}
        run = lambda *args: subprocess.run([sys.executable, *args], cwd=dst, env=env, capture_output=True, text=True)
        def edit(rel, fn):
            f = dst / rel; old = f.read_bytes(); f.write_bytes(fn(old)); return lambda: f.write_bytes(old)
        first_png = next(d["path"] for d in json.loads((dst / "data/eval/manifests/dev_v1.json").read_text())["docs"] if d["path"].endswith(".png"))
        plants = [("untouched copy passes the manifest check", None, ["-m", "evalkit", "check"], 0, ""),
                  ("untouched copy passes verify", None, ["scripts/m1_audit.py", "verify"], 0, ""),
                  ("a committed raw row is edited", lambda: edit("evals/m1/runs/dev_v1__regex_baseline/raw.jsonl", lambda b: b.replace(b'"call": "ok"', b'"call": "exception"', 1)), ["scripts/m1_audit.py", "floor-check"], 1, "rescore"),
                  ("a frozen label is edited", lambda: edit("data/eval/manifests/dev_v1.json", lambda b: b.replace(b'"total": ', b'"total": 9', 1)), ["-m", "evalkit", "check"], 1, "content_sha256"),
                  ("an evaluation file's bytes are changed", lambda: edit(first_png, lambda b: b + b"x"), ["-m", "evalkit", "check"], 1, "sha256 mismatch"),
                  ("a frozen hash is edited", lambda: edit("data/eval/manifests/FROZEN.json", lambda b: b.replace(b'"dev_v1": "', b'"dev_v1": "0', 1)), ["-m", "evalkit", "check"], 1, "FROZEN"),
                  ("a legacy evals/*.json file is modified", lambda: edit("evals/report_clean_text_regex_baseline_v2.json", lambda b: b + b" "), ["scripts/m1_audit.py", "verify"], 1, "legacy evidence file was modified"),
                  ("a held-out ledger entry is deleted", lambda: edit("evals/m1/heldout_ledger.json", lambda b: json.dumps({"entries": json.loads(b)["entries"][:1]}).encode()), ["scripts/m1_audit.py", "verify"], 1, "ledger"),
                  ("a threshold is 'chosen' on the held-out set", lambda: edit("evals/m1/thresholds.json", lambda b: json.dumps({"status": "set_on_dev", "chosen_on": "heldout_v1", "auto_accept_min_confidence": 0.4}).encode()),
                   ["-m", "evalkit", "run", "--dataset", "data/eval/manifests/dev_v1.json", "--provider", "regex_baseline", "--out", str(pathlib.Path(t) / "o")], 2, "dev_v1")]
        for label, mutate, cmd, want_rc, needle in plants:
            undo = mutate() if mutate else None; r = run(*cmd); out = r.stdout + r.stderr
            ok = (r.returncode == 0) if want_rc == 0 else (r.returncode != 0 and needle in out)
            if undo: undo()
            results.append(dict(case=label, exit=r.returncode, detected=ok, expected_text=needle)); 
            if not ok: problems.append(f"not detected: {label} (exit {r.returncode}): {out.strip()[-200:]}")
    write("negative_check.json", dict(ok=not problems, problems=problems, cases=results))
    print("negative-check-m1:", "PASS" if not problems else "FAIL", *problems); return 1 if problems else 0


REQUIRED_TESTS = ["test_hand_calculated_field_outcomes_and_accounting", "test_hand_calculated_issue_confusion_precision_recall", "test_hand_calculated_review_silent_errors_latency_cost",
                  "test_every_injected_fault_becomes_a_counted_failure_never_a_skip", "test_unsupported_formats_are_refused_before_any_provider_call_with_the_planted_reason",
                  "test_exact_bytes_reach_the_adapter_for_text_png_jpeg_and_pdf", "test_gemini_adapter_puts_the_pdf_and_png_bytes_on_the_wire", "test_oracle_scores_100_percent_only_if_every_byte_arrived",
                  "test_heldout_runs_need_final_and_are_ledgered_once", "test_live_runs_need_confirmation_pinned_model_and_an_approved_provider", "test_rescore_reproduces_the_report_and_detects_tampering", "test_live_check_accepts_only_frozen_manifests", "test_cli_refuses_an_unfrozen_manifest_before_touching_any_provider", "test_live_runs_ignore_out_dir_and_ledger_overrides", "test_ambiguous_documents_are_unclear_and_never_auto_completed",
                  "test_splits_are_disjoint_and_frozen", "test_sizes_the_brief_requires", "test_preflight_classifies_by_content_not_extension", "test_generator_reproduces_labels_text_and_pdf_bytes"]


def cmd_verify(a):
    problems = []
    need = lambda p: (ROOT / p).exists() or problems.append(f"missing deliverable: {p}")
    for p in ("scripts/generate_eval_sets.py", "src/evalkit/metrics.py", "src/evalkit/runner.py", "src/evalkit/cli.py", "tests/test_evalkit_metrics.py", "tests/test_evalkit_manifest.py", "docs/EVAL_LABELLING.md",
              "docs/milestones/M1.md", "evals/m1/thresholds.json", "evals/m1/approved_providers.json", "evals/m1/heldout_ledger.json", "data/eval/manifests/FROZEN.json", *[f"data/eval/manifests/{s}.json" for s in SETS],
              "artifacts/milestones/M1/eval_metrics_junit.xml", "artifacts/milestones/M1/regression_offline.json", "artifacts/milestones/M1/floor_check.json", "artifacts/milestones/M1/live_guard_transcript.txt", "artifacts/milestones/M1/negative_check.json"): need(p)
    if problems: return finish(problems)
    for n in ("regression_offline.json", "floor_check.json", "negative_check.json"):
        j = json.loads((EVID / n).read_text())
        if not j["ok"]: problems.append(f"{n} records a failure: {j['problems']}")
    j = ET.parse(EVID / "eval_metrics_junit.xml").getroot(); suites = [j] if j.tag == "testsuite" else list(j)
    tests = sum(int(s.get("tests", 0)) for s in suites); bad = sum(int(s.get("failures", 0)) + int(s.get("errors", 0)) for s in suites)
    names = {c.get("name", "").split("[")[0] for c in j.iter("testcase")}
    if tests < 67 or bad: problems.append(f"eval-metrics-test junit: {tests} tests, {bad} failed/errored")
    for t in REQUIRED_TESTS:
        if t not in names: problems.append(f"required test not in the junit evidence: {t}")
    g = (EVID / "live_guard_transcript.txt").read_text()
    if g.count("exit status: 0") or g.count("exit status:") < 9: problems.append("live guard transcript shows an unrefused case or too few cases")
    for s in SETS:
        for prov in PROVIDERS:
            rd = RUNS / run_id(s, prov); m = metrics_of(rd) if rd.is_dir() else None
            if m is None: problems.append(f"missing committed run {rd.name}"); continue
            if not m["reconciliation"]["ok"]: problems.append(f"{rd.name} does not reconcile")
            c = m["counts"]; mf = json.loads((MAN / f"{s}.json").read_text())
            if c["processed"] + c["failed"] + c["unsupported"] != len(mf["docs"]) or c["manifest_total"] != len(mf["docs"]): problems.append(f"{rd.name}: denominators do not reconcile to the manifest total")
            meta = json.loads((rd / "run.json").read_text())["dataset"]
            if meta["content_sha256"] != mf["content_sha256"]: problems.append(f"{rd.name}: run used a different manifest version than the committed one")
    led = json.loads((ROOT / "evals/m1/heldout_ledger.json").read_text())["entries"]
    held = json.loads((MAN / "heldout_v1.json").read_text())["content_sha256"]
    if {e["run_id"] for e in led if e["content_sha256"] == held} != {run_id("heldout_v1", p) for p in PROVIDERS}: problems.append("held-out ledger entries do not match the committed held-out runs")
    legacy = json.loads(LEGACY.read_text())
    for p in sorted((ROOT / "evals").glob("*.json")):
        if hashlib.sha256(p.read_bytes()).hexdigest() != legacy.get(p.name): problems.append(f"legacy evidence file was modified: evals/{p.name}")
    if set(legacy) != {p.name for p in (ROOT / "evals").glob("*.json")}: problems.append("evals/*.json set differs from the recorded legacy set")
    th = json.loads((ROOT / "evals/m1/thresholds.json").read_text())
    if th["status"] == "set_on_dev" and th.get("chosen_on") != "dev_v1": problems.append("threshold not chosen on dev")
    status = (ROOT / "docs/STATUS.md").read_text()
    cited = set(re.findall(r"tests/test_evalkit_(?!v3\b)\w+\.py::(\w+)", status))      # test_evalkit_v3.py is M4 evidence (verify-m4)
    if not cited: problems.append("docs/STATUS.md cites no M1 test ids")
    for t in cited - names: problems.append(f"docs/STATUS.md cites a test that is not in the junit evidence: {t}")
    m1 = (ROOT / "docs/milestones/M1.md").read_text()
    for h in ("## Five-line founder summary", "## Public-post fact sheet", "## Mocked versus live evidence", "## Known gaps"):
        if h not in m1: problems.append(f"docs/milestones/M1.md lacks '{h}'")
    five = re.search(r"## Five-line founder summary\n+((?:.+\n?){1,8})", m1)
    if not five or len([l for l in five.group(1).splitlines() if l.strip().startswith(("1.", "2.", "3.", "4.", "5."))]) != 5: problems.append("founder summary is not exactly five numbered lines")
    for p in list(EVID.rglob("*")) + list(RUNS.rglob("*")):
        if p.is_file() and re.search(r"AIza[0-9A-Za-z_\-]{20,}|gsk_[A-Za-z0-9]{20,}|sk-[A-Za-z0-9_\-]{20,}", p.read_text(errors="ignore")): problems.append(f"credential-like string in {p.relative_to(ROOT)}")
    return finish(problems)


def finish(problems):
    write("verify.json", dict(ok=not problems, problems=problems))
    print("verify-m1:", "PASS" if not problems else "FAIL"); [print("  -", p) for p in problems]; return 1 if problems else 0


if __name__ == "__main__":
    ap = argparse.ArgumentParser(); ap.add_argument("cmd", choices=["regression-offline", "produce", "floor-check", "guards", "negative-check", "verify"]); a = ap.parse_args()
    sys.exit({"regression-offline": cmd_regression_offline, "produce": cmd_produce, "floor-check": cmd_floor_check, "guards": cmd_guards, "negative-check": cmd_negative_check, "verify": cmd_verify}[a.cmd](a))
