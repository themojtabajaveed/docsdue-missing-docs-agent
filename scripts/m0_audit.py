#!/usr/bin/env python3
"""M0 evidence tooling. Subcommands:

  baseline  Run the existing offline pytest suite, the offline (regex) evals and the engine CLI inside a throwaway copy of the
            working tree, so the checkout is never polluted. Secrets are scrubbed from the environment and the run is wrapped in
            a network namespace (`unshare -rn`) when the host allows it. Failures are recorded, never hidden. Exit 1 if anything failed.
  audit     Read-only facts: eval manifest (sha256, size, detected vs declared type, what the loader actually sends), denominators
            recomputed from the labels, committed-report consistency, rule doc_types the extractor cannot emit, test inventory.
  negative-check  Corrupt a throwaway copy and require `verify` to fail on each planted error (proves the verifier is not vacuous).
  verify    Check the M0 deliverables exist and are internally consistent (STATUS.md must cite real paths and real test IDs).

Everything is written to artifacts/milestones/M0/. This script never calls a model provider and never touches the network.
"""
import argparse, datetime as dt, hashlib, json, mimetypes, os, pathlib, platform, re, shutil, subprocess, sys, tempfile, time
import xml.etree.ElementTree as ET

ROOT = pathlib.Path(__file__).resolve().parents[1]
OUT = ROOT / "artifacts" / "milestones" / "M0"
FIELDS = ("doc_type", "date", "total", "counterparty")
SECRET_NAME = re.compile(r"(KEY|TOKEN|SECRET|PASSWORD|_PROXY$|^SUPABASE_)", re.I)


M2_DB_TESTS = ("test_migrations", "test_isolation", "test_db_security", "test_api_auth", "test_api_functional", "test_persistence", "test_static_guards",
               # M3a: database-backed intake suites, the parser sandbox (needs real namespaces and a real privilege drop, which `unshare -rn` cannot give)
               # and the real ClamAV suite (needs the system clamd and signatures). They run under `make verify-m3a`.
               "test_intake_db", "test_intake_api", "test_upload_faults", "test_intake_sandbox", "test_scanner_clamav",
               # M3b: client links (database and HTTP), previews (database, worker, sandbox), link faults, and the real-browser page tests. Run under `make verify-m3b`.
               "test_links_db", "test_links_api", "test_preview", "test_link_faults", "test_upload_page_browser",
               # M4: extraction against a real database, the sandbox and a loopback fake provider (the pure unit tests stay in the baseline). Run under `make verify-m4`.
               "test_extraction_db", "test_extraction_worker", "test_extraction_api", "test_provider_faults", "test_evalkit_v3",
               # M5: the checklist tables as the real roles, and the checklist API on real uploads (the engine, safety and property tests stay in the baseline). Run under `make verify-m5`.
               "test_checklist_db", "test_checklist_api",
               # M6: drafts and approval on a real database, and the staff screen in a real browser. Run under `make verify-m6`.
               "test_drafts_db", "test_drafts_api", "test_staff_ui_browser",
               # M7: send intents and races against a real database and the loopback fake mail provider. Run under `make verify-m7`.
               "test_dispatch", "test_send_races",
               # M8: hand-offs, send reports and four-eyes on a real database, and the hand-off buttons in a real browser (the link builder stays in the baseline). Run under `make verify-m8`.
               "test_handoff_db", "test_handoff_api", "test_handoff_ui_browser", "test_demo_modes",
               # M9: the review queue and proof chain on a real database, and the review screen in a real browser. Run under `make verify-m9`.
               "test_review_queue", "test_review_ui_browser",
               # M10: the public site's storage on a real database, and the public site in a real browser (the HTTP and abuse tests stay in the baseline). Run under `make verify-m10`.
               "test_public_db", "test_public_ui_browser", "test_sample_demo_browser", "test_brand_browser",
               # Later browser suites on the public demo (#53, #67): Chromium on loopback. Run under `make verify-m10` and in the full suite.
               "test_sample_labels_browser", "test_queue_detail_loading_browser",
               # Integration preview: a git checkout (git ls-files: #21, #23; they run under verify-m10 and verify-compliance), Chromium on
               # loopback (#23/#45; verify-compliance), and PostgreSQL plus Chromium (#27; the full suite). None of them works in this offline copy.
               "test_product_name", "test_public_legal", "test_public_legal_browser", "test_staff_edge_browser")


def now():
    return dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")


def git(*args):
    return subprocess.run(["git", "-C", str(ROOT), *args], capture_output=True, text=True)


def repo_state():
    porcelain = [l for l in git("status", "--porcelain").stdout.splitlines() if not l[3:].startswith("artifacts/")]
    return dict(commit=git("rev-parse", "HEAD").stdout.strip(), branch=git("rev-parse", "--abbrev-ref", "HEAD").stdout.strip(),
                dirty=bool(porcelain), dirty_paths=[l[3:] for l in porcelain][:50])


def write_json(name, obj):
    OUT.mkdir(parents=True, exist_ok=True)
    (OUT / name).write_text(json.dumps(obj, indent=2, sort_keys=True) + "\n")


def scrubbed_env():
    return {k: v for k, v in os.environ.items() if not SECRET_NAME.search(k)}


def can_isolate_network():
    try:
        return subprocess.run(["unshare", "-rn", "true"], capture_output=True, timeout=10).returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        return False


def stage_copy():
    """Copy tracked + untracked-not-ignored files (not artifacts/) to a temp dir. Tests run there, so they cannot dirty the checkout."""
    names = git("ls-files", "--cached", "--others", "--exclude-standard", "-z").stdout.split("\0")
    tmp = pathlib.Path(tempfile.mkdtemp(prefix="m0_baseline_"))
    for n in filter(None, names):
        src = ROOT / n
        if n.startswith("artifacts/") or not src.is_file():
            continue
        dst = tmp / n
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src, dst)
    return tmp


def run(cmd, cwd, env, isolate, log_name):
    full = (["unshare", "-rn"] if isolate else []) + cmd
    t0 = time.monotonic()
    p = subprocess.run(full, cwd=cwd, env=env, capture_output=True, text=True)
    (OUT / log_name).write_text(f"$ {' '.join(full)}\n(exit {p.returncode})\n\n--- stdout ---\n{p.stdout}\n--- stderr ---\n{p.stderr}")
    return dict(command=" ".join(full), exit_code=p.returncode, seconds=round(time.monotonic() - t0, 2), log=log_name), p


def junit_counts(path):
    root = ET.parse(path).getroot()
    c = dict(tests=0, passed=0, failed=0, errors=0, skipped=0, xfailed=0)
    for tc in root.iter("testcase"):
        c["tests"] += 1
        kinds = {ch.tag: ch for ch in tc if ch.tag in ("failure", "error", "skipped")}
        if "failure" in kinds: c["failed"] += 1
        elif "error" in kinds: c["errors"] += 1
        elif "skipped" in kinds:
            if "xfail" in (kinds["skipped"].get("type", "") + kinds["skipped"].get("message", "")).lower(): c["xfailed"] += 1
            else: c["skipped"] += 1
        else: c["passed"] += 1
    return c


def eval_summary(d):
    return dict(docs=d.get("docs"), field_accuracy=d.get("field_accuracy"), issue_detection_accuracy=d.get("issue_detection_accuracy"),
                by_category={k: [v["correct"], v["total"]] for k, v in d.get("by_category", {}).items()},
                not_evaluated=len(d["not_evaluated"]) if "not_evaluated" in d else "key absent (older report schema)",
                answered_by=d.get("answered_by", "key absent (older report schema)"))


def baseline_ok(steps, counts):
    """True only if EVERY step exited 0 (make_report, pytest, both evals, engine CLI) and the junit file shows tests that ran and passed."""
    return bool(steps) and all(x["exit_code"] == 0 for x in steps) and counts["tests"] > 0 and counts["failed"] == 0 and counts["errors"] == 0 \
        and not counts.get("junit_missing_or_unreadable")


def cmd_baseline(_):
    OUT.mkdir(parents=True, exist_ok=True)
    state, started = repo_state(), now()
    isolate, env = can_isolate_network(), scrubbed_env()
    tmp = stage_copy()
    py = sys.executable
    steps = []
    (OUT / "baseline_junit.xml").unlink(missing_ok=True)      # a stale file from an earlier run must never stand in for this run
    try:
        # Does evals/REPORT.md reproduce from the committed raw JSON? (done before the evals below overwrite anything)
        committed = {p.name: json.loads(p.read_text()) for p in sorted((tmp / "evals").glob("report_*.json"))}
        before_md = (tmp / "evals" / "REPORT.md").read_text()
        s, _p = run([py, "src/extract/make_report.py"], tmp, env, isolate, "baseline_make_report.txt"); steps.append(s)
        report_md_reproducible = (tmp / "evals" / "REPORT.md").read_text() == before_md
        # Existing offline pytest suite, unchanged.
        # The PostgreSQL-backed M2 suites need server binaries and their own throwaway cluster (and `unshare -rn` cannot switch to the postgres user): they run under `make verify-m2`.
        ignore = [f"--ignore=tests/{t}.py" for t in M2_DB_TESTS]
        s, p = run([py, "-m", "pytest", "tests", *ignore, "-q", "-p", "no:cacheprovider", f"--junitxml={OUT / 'baseline_junit.xml'}"], tmp, env, isolate, "baseline_pytest.txt")
        steps.append(s)
        ver = subprocess.run([py, "-m", "pytest", "--version"], capture_output=True, text=True)
        # Offline evals and engine CLI, using the commands documented in the README.
        for name, cmd, log in (("clean", ["--set", "clean"], "baseline_eval_clean.txt"), ("evalset", ["--set", "evalset"], "baseline_eval_evalset.txt")):
            s, p = run([py, "src/extract/run_eval.py", *cmd, "--provider", "regex_baseline"], tmp, env, isolate, log); steps.append(s)
        s, p = run([py, "src/checklist/engine.py"], tmp, env, isolate, "baseline_engine_cli.txt"); steps.append(s)
        drift = {}
        for name, d in committed.items():
            if "regex_baseline" not in name:
                continue
            fresh = json.loads((tmp / "evals" / name).read_text())
            drift[name] = dict(committed=eval_summary(d), regenerated_from_current_code=eval_summary(fresh), identical_summary=eval_summary(d) == eval_summary(fresh))
        try: counts = junit_counts(OUT / "baseline_junit.xml")
        except (OSError, ET.ParseError): counts = dict(tests=0, passed=0, failed=0, errors=0, skipped=0, xfailed=0, junit_missing_or_unreadable=True)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    write_json("baseline_eval_drift.json", dict(
        note="Offline regex evals regenerated from current code vs the committed report JSON. Differences are recorded, not edited away. "
             "Committed evals/*.json were NOT modified (this ran in a throwaway copy).",
        report_md_reproducible_from_committed_json=report_md_reproducible, reports=drift))
    result = dict(milestone="M0", started_utc=started, finished_utc=now(), repo=state, python=platform.python_version(), platform=platform.platform(),
                  pytest=ver.stdout.strip() or ver.stderr.strip(), network_isolated=isolate, env_vars_scrubbed_count=len(set(os.environ) - set(env)),   # count only: host variable names are not recorded in the repo
                  working_copy="throwaway copy of the working tree (artifacts/ excluded)", steps=steps, tests=counts,
                  failed_steps=[x["command"] for x in steps if x["exit_code"] != 0],
                  ok=baseline_ok(steps, counts))
    write_json("baseline.json", result)
    print(json.dumps({k: result[k] for k in ("ok", "tests", "network_isolated", "python")}, indent=2))
    if not result["ok"]:
        print("BASELINE FAILED: see artifacts/milestones/M0/baseline_*.txt", file=sys.stderr); sys.exit(1)


def sniff(data):
    if data.startswith(b"\x89PNG\r\n\x1a\n"): return "image/png"
    if data.startswith(b"%PDF-"): return "application/pdf"
    if data.startswith(b"\xff\xd8\xff"): return "image/jpeg"
    try: data.decode("utf-8"); return "text/plain"
    except UnicodeDecodeError: return "application/octet-stream"


def collect_tests():
    p = subprocess.run([sys.executable, "-m", "pytest", "tests", "--collect-only", "-q", "-p", "no:cacheprovider"], cwd=ROOT, capture_output=True, text=True,
                       env={**scrubbed_env(), "PYTHONDONTWRITEBYTECODE": "1"})
    return [l.strip() for l in p.stdout.splitlines() if "::" in l], p.returncode


def cmd_audit(_):
    OUT.mkdir(parents=True, exist_ok=True)
    sys.path.insert(0, str(ROOT / "src" / "extract"))
    import providers, prompt                      # imports only; no provider is instantiated, no network
    ev = ROOT / "data" / "evalset"
    labels = json.loads((ev / "labels.json").read_text()); docs = labels["docs"]
    manifest, mismatches = [], []
    for d in docs:
        raw = (ev / d["file"]).read_bytes(); sniffed = sniff(raw); declared = mimetypes.guess_type(d["file"])[0] or "none"
        text, img, mime = providers.load_input(ev / d["file"])
        modality = "image-bytes" if img is not None else "text"
        if sniffed != (mime if img is not None else "text/plain"): mismatches.append(d["file"])
        manifest.append(dict(file=d["file"], sha256=hashlib.sha256(raw).hexdigest(), bytes=len(raw), category=d["category"], issue=d["issue"],
                             declared_mime=declared, sniffed_mime=sniffed, loader_sends=modality, loader_mime=mime,
                             labelled_fields={k: d.get(k) is not None for k in FIELDS}))
    write_json("eval_manifest.json", dict(dataset="data/evalset", labels_sha256=hashlib.sha256((ev / "labels.json").read_bytes()).hexdigest(),
                                         client=labels["client"], period=labels["period"], docs=manifest))
    per_field = {k: sum(d.get(k) is not None for d in docs) for k in FIELDS}
    clean_docs = sum(1 for c in (ROOT / "data" / "synthetic_clients").iterdir() for d in json.loads((c / "expected.json").read_text())["present"] if "total" in d)
    reports = []
    for p in sorted((ROOT / "evals").glob("report_*.json")):
        r = json.loads(p.read_text()); den = per_field if r["set"] == "evalset" else {k: clean_docs for k in FIELDS}
        implied = {k: (round(v * den[k]) if v is not None else None) for k, v in r["field_accuracy"].items()}
        consistent = all(v is None or abs(v * den[k] - implied[k]) < 0.03 for k, v in r["field_accuracy"].items())
        exceptions = [e for e in r.get("errors", []) if ": wrong " not in e]
        reports.append(dict(file=p.name, provider=r["provider"], model=r.get("model"), set=r["set"], docs_recorded=r["docs"], denominators_from_labels=den,
                            implied_correct_per_field=implied, accuracy_matches_integer_counts=consistent, answered_by=r.get("answered_by", "absent"),
                            image_docs_unsupported_listed=len(r["not_evaluated"]) if "not_evaluated" in r else "absent (older report schema; no unsupported-input accounting)",
                            exception_errors=len(exceptions), miss_errors=len(r.get("errors", [])) - len(exceptions),
                            category_total=sum(v["total"] for v in r["by_category"].values())))
    md = (ROOT / "evals" / "REPORT.md").read_text()
    sections = re.findall(r"^## (\w+) set, inputs=(\w+): (.+?) \[(.+?)\]$", md, re.M)
    json_providers = {(r["set"], r["provider"]) for r in reports}
    unbacked = [f"{s}/{p}" for s, _i, p, _t in sections if (s, p) not in json_providers]
    rule_gaps = {}
    import yaml
    for f in sorted((ROOT / "rules").glob("*.yaml")):
        y = yaml.safe_load(f.read_text())
        bad = sorted({t for r in y["required"] + y.get("conditional", []) for t in r["doc_types"] if t not in prompt.DOC_TYPES})
        rule_gaps[f.name] = bad
    tests, rc = collect_tests()
    (OUT / "tests_collected.txt").write_text("\n".join(tests) + "\n")
    suffixes = sorted({pathlib.Path(m["file"]).suffix for m in manifest})
    write_json("audit.json", dict(
        generated_utc=now(), repo=repo_state(),
        evalset=dict(attempted=len(docs), per_field_label_denominators=per_field, null_label_docs=[d["file"] for d in docs if d.get("total") is None],
                     by_category={c: sum(d["category"] == c for d in docs) for c in sorted({d["category"] for d in docs})},
                     by_issue={c: sum(d["issue"] == c for d in docs) for c in sorted({d["issue"] for d in docs})},
                     extensions=suffixes, image_files=sum(m["loader_sends"] == "image-bytes" for m in manifest),
                     pdf_files=sum(m["sniffed_mime"] == "application/pdf" for m in manifest),
                     sniffed_vs_loader_mismatches=mismatches),
        clean_pack=dict(documents_with_totals=clean_docs),
        committed_reports=reports,
        report_md_sections_without_raw_json=unbacked,
        rule_doc_types_outside_extractor_vocabulary=rule_gaps,
        loader_policy="providers.load_input sends bytes for .png/.jpg/.jpeg/.pdf by file suffix and ignores the --inputs flag; the evalset branch of run_eval reads labelled files directly",
        tests_collected=len(tests), collect_exit_code=rc))
    print(f"audit written: {len(docs)} docs, {sum(m['loader_sends'] == 'image-bytes' for m in manifest)} sent as image bytes, "
          f"{len(tests)} tests collected, unbacked REPORT.md sections: {unbacked}")


def cmd_negative_check(_):
    """Prove the verifier can fail. Corrupts a throwaway copy three ways (bad test ID, bad path, failed baseline, plus a 'tested' row with no test
    ID) and requires `verify` to exit 1 and name each one. Writes artifacts/milestones/M0/negative_check.json."""
    OUT.mkdir(parents=True, exist_ok=True)
    tmp = stage_copy()
    try:
        shutil.copytree(ROOT / "artifacts", tmp / "artifacts", dirs_exist_ok=True)
        st = tmp / "docs" / "STATUS.md"; text = st.read_text()
        mutations = {"bad_test_id": ("`tests/test_engine.py::test_gaps_detected`", "`tests/test_engine.py::test_does_not_exist`"),
                     "bad_path": ("`src/validate.py`", "`src/nope.py`"),
                     "tested_row_without_test_id": ("| tested | `src/pipeline.py` | `tests/test_pipeline.py::test_pipeline_matches_ground_truth_checklist`, `tests/test_pipeline.py::test_chase_only_when_needed` |",
                                                    "| tested | `src/pipeline.py` | |")}
        for name, (a, b) in mutations.items():
            if a not in text: raise SystemExit(f"negative-check cannot run: STATUS.md no longer contains the text used for '{name}'; update the mutation")
            text = text.replace(a, b, 1)
        st.write_text(text)
        # This file is the very thing being produced, so the copy needs a stand-in or verify would stop at "missing deliverable" before reaching the planted errors.
        (tmp / "artifacts" / "milestones" / "M0" / "negative_check.json").write_text(json.dumps(dict(ok=True, stand_in_for_the_copy=True)))
        bj = tmp / "artifacts" / "milestones" / "M0" / "baseline.json"; b = json.loads(bj.read_text()); b["ok"] = False; bj.write_text(json.dumps(b))
        p = subprocess.run([sys.executable, "scripts/m0_audit.py", "verify"], cwd=tmp, env=scrubbed_env(), capture_output=True, text=True)
        problems = json.loads((tmp / "artifacts" / "milestones" / "M0" / "verify.json").read_text())["problems"]
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    expected = {"bad_test_id": "test_does_not_exist", "bad_path": "src/nope.py", "tested_row_without_test_id": "marked tested but cites no test ID",
                "failed_baseline": "baseline.json says the baseline failed"}
    detected = {k: any(v in x for x in problems) for k, v in expected.items()}
    ok = p.returncode == 1 and all(detected.values())
    write_json("negative_check.json", dict(generated_utc=now(), ok=ok, verify_exit_code=p.returncode, expected_detections=detected, problems_reported=problems,
                                          note="Problems not listed in expected_detections (e.g. 'baseline commit is not an ancestor') come from the copy having no .git; they are irrelevant here."))
    print(json.dumps(dict(ok=ok, verify_exit_code=p.returncode, detected=detected), indent=2))
    if not ok: sys.exit(1)


STATUS_VALUES = {"tested", "implemented", "planned", "unknown"}
PATH_TOKEN = re.compile(r"`((?:src|rules|scripts|tests|data|docs|evals|n8n|artifacts)/[^`\s]*|README\.md|Makefile|db_schema\.sql|requirements[\w.-]*)`")
TEST_TOKEN = re.compile(r"(tests/[\w/]+\.py::\w+)")


def cmd_verify(_):
    problems, notes = [], []
    need = ["docs/STATUS.md", "docs/DECISIONS.md", "docs/RISK_REGISTER.md", "Makefile", "requirements-dev.lock", ".python-version",
            *[f"artifacts/milestones/M0/{n}" for n in ("baseline.json", "baseline_junit.xml", "audit.json", "eval_manifest.json", "tests_collected.txt", "negative_check.json", "setup_transcript.txt")]]
    for n in need:
        if not (ROOT / n).is_file(): problems.append(f"missing deliverable: {n}")
    if problems:
        return finish(problems, notes)
    base = json.loads((OUT / "baseline.json").read_text())
    if not base["ok"]: problems.append("baseline.json says the baseline failed")
    if base["tests"]["tests"] < 30: problems.append(f"baseline ran only {base['tests']['tests']} tests")
    if not base["network_isolated"]: notes.append("network isolation was NOT available on this host; secrets were scrubbed but the network was not blocked")
    if not json.loads((OUT / "negative_check.json").read_text())["ok"]: problems.append("negative_check.json says the verifier did not detect planted errors")
    transcript = (OUT / "setup_transcript.txt").read_text()
    if "No broken requirements found." not in transcript or "Python 3.12" not in transcript: problems.append("setup_transcript.txt does not show a successful Python 3.12 `make setup` (pip check clean)")
    collected = set((OUT / "tests_collected.txt").read_text().split())
    collected |= {c.split("[")[0] for c in collected}          # a parametrized test may be cited by its base name
    status = (ROOT / "docs" / "STATUS.md").read_text()
    for t in sorted(set(TEST_TOKEN.findall(status))):
        if t not in collected: problems.append(f"STATUS.md cites a test ID that does not exist: {t}")
    for tok in sorted(set(PATH_TOKEN.findall(status))):
        if "::" in tok: continue                      # test IDs are checked above
        exists = bool(list(ROOT.glob(tok))) if "*" in tok else (ROOT / tok.rstrip("/")).exists()
        if not exists: problems.append(f"STATUS.md cites a path that does not exist: {tok}")
    m = re.search(r"^## (?:\d+\. )?Gap matrix\n(.*?)(?=^## |\Z)", status, re.M | re.S)
    rows = [l for l in (m.group(1).splitlines() if m else []) if l.startswith("|") and not re.match(r"^\|[\s:-]+\|", l)][1:]
    if len(rows) < 15: problems.append(f"gap matrix has only {len(rows)} rows")
    for l in rows:
        cells = [c.strip() for c in l.strip().strip("|").split("|")]
        if len(cells) != 5: problems.append(f"gap matrix row does not have 5 columns: {l[:60]}"); continue
        comp, st, paths, tests, _n = cells
        if st not in STATUS_VALUES: problems.append(f"gap matrix status '{st}' not in {sorted(STATUS_VALUES)} for {comp}")
        if st == "tested" and not TEST_TOKEN.search(tests): problems.append(f"'{comp}' is marked tested but cites no test ID")
        if st != "planned" and not PATH_TOKEN.search(paths): problems.append(f"'{comp}' cites no repository path")
    risks = (ROOT / "docs" / "RISK_REGISTER.md").read_text()
    if len(re.findall(r"^\| R\d+ ", risks, re.M)) < 10: problems.append("RISK_REGISTER.md has fewer than 10 risks")
    if len(re.findall(r"^## ADR-\d+", (ROOT / "docs" / "DECISIONS.md").read_text(), re.M)) < 2: problems.append("DECISIONS.md has fewer than 2 ADRs")
    pdp = ROOT / "docs" / "PILOT_DISCOVERY.md"
    if not pdp.is_file():                   # internal-only: left out of the public copy, so its checks are skipped, loudly
        notes.append("docs/PILOT_DISCOVERY.md is internal-only and not in this copy: its section checks were skipped")
    else:
        pd = pdp.read_text()
        for h in ("Interview guide", "Existing-tool comparison", "Evidence log"):
            if h not in pd: problems.append(f"PILOT_DISCOVERY.md lacks section: {h}")
        if "validated" in pd.lower() and "not validated" not in pd.lower(): notes.append("PILOT_DISCOVERY.md mentions 'validated': check it does not claim demand is validated")
    audit = json.loads((OUT / "audit.json").read_text())
    if audit["collect_exit_code"] != 0: problems.append("pytest collection failed during audit")
    if audit["evalset"]["attempted"] != sum(audit["evalset"]["by_category"].values()): problems.append("evalset category counts do not sum to attempted")
    anc = git("merge-base", "--is-ancestor", base["repo"]["commit"], "HEAD")
    if anc.returncode != 0: problems.append("baseline commit is not an ancestor of HEAD")
    finish(problems, notes, base, audit)


def finish(problems, notes, base=None, audit=None):
    ok = not problems
    write_json("verify.json", dict(generated_utc=now(), ok=ok, problems=problems, notes=notes))
    lines = ["# M0 verification summary", "", f"Result: **{'PASS' if ok else 'FAIL'}** (generated {now()})", ""]
    if base:
        t = base["tests"]
        lines += [f"- Baseline commit `{base['repo']['commit'][:10]}` on `{base['repo']['branch']}` (dirty: {base['repo']['dirty']}), Python {base['python']}, {base['pytest']}",
                  f"- Offline pytest: {t['passed']} passed, {t['failed']} failed, {t['errors']} errors, {t['xfailed']} expected-failures (known gaps), {t['skipped']} skipped",
                  f"- Network isolated: {base['network_isolated']}; secret-like environment variables scrubbed: {base['env_vars_scrubbed_count']}"]
    if audit:
        e = audit["evalset"]
        lines += [f"- Evalset: {e['attempted']} attempted; label denominators {e['per_field_label_denominators']}; {e['image_files']} image files sent as bytes; {e['pdf_files']} PDFs",
                  f"- REPORT.md sections with no raw JSON behind them: {audit['report_md_sections_without_raw_json'] or 'none'}",
                  f"- Rule doc_types the extractor cannot emit: {json.dumps(audit['rule_doc_types_outside_extractor_vocabulary'])}"]
    lines += ["", "## Problems", *(f"- {p}" for p in problems or ["none"]), "", "## Notes", *(f"- {n}" for n in notes or ["none"])]
    (OUT / "summary.md").write_text("\n".join(lines) + "\n")
    print("\n".join(lines))
    sys.exit(0 if ok else 1)


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    for name, fn in (("baseline", cmd_baseline), ("audit", cmd_audit), ("negative-check", cmd_negative_check), ("verify", cmd_verify)):
        sub.add_parser(name).set_defaults(fn=fn)
    a = ap.parse_args(); a.fn(a)
