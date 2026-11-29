"""python -m evalkit {check|run|rescore}   (run with PYTHONPATH=src). Exit codes: 0 ok, 1 a check failed, 2 refused or unreconciled."""
import argparse, datetime as dt, json, pathlib, re, sys
from . import ROOT, ledger, manifest, runner


def _manifests(root=ROOT):
    return [manifest.load(root / "data" / "eval" / "manifests" / f"{n}.json") for n in ("regression_v1", "dev_v1", "heldout_v1")]


def cmd_check(a):
    ms = _manifests(); problems = []
    for m in ms: problems += [f"{m['name']}: {p}" for p in manifest.validate(m)]
    problems += manifest.check_disjoint(ms) + manifest.frozen_problems(ms)
    held = next(m for m in ms if m["name"] == "heldout_v1"); supported = sum(d["expected_outcome"] == "extract" for d in held["docs"])
    if supported < 200: problems.append(f"held-out set has {supported} extractable documents, the brief requires at least 200")
    for m in ms: print(f"{m['name']}: {len(m['docs'])} docs, content_sha256 {m['content_sha256'][:12]}")
    print("manifest problems:", len(problems)); [print("  -", p) for p in problems]
    return 1 if problems else 0


def cmd_run(a):
    path = pathlib.Path(a.dataset); m = manifest.load(path if path.is_absolute() else ROOT / path)
    if (m["split"] == "heldout") != a.final: raise SystemExit(f"split '{m['split']}': held-out sets run only with --final, and --final is only for the held-out set")
    if a.final and a.tau is not None: raise SystemExit("--tau cannot be set on a held-out run: thresholds are chosen on the development set only")
    kind = runner.check_provider_spec(a.provider, a.confirm_synthetic)
    if kind == "live": runner.check_live_dataset(m, path)             # before any credential is read: only frozen manifests may reach a live provider
    if a.schema == "v3":
        if kind != "live": raise SystemExit("--schema v3 runs a pinned model through the M4 extraction path; offline baselines stay on v2")
        from . import v3
        provider = v3.V3Provider(a.provider)
    else: provider = runner.build_provider(a.provider, m)
    prices = json.loads(pathlib.Path(a.prices).read_text()) if a.prices else None
    rid = a.run_id or f"{m['name']}__{re.sub(r'[^A-Za-z0-9._-]+', '-', a.provider)}__{dt.datetime.now(dt.timezone.utc).strftime('%Y%m%dT%H%M%SZ')}"
    tau, src = (a.tau, "cli_override") if a.tau is not None else (None, None)
    if a.schema == "v3": rid = a.run_id or rid.replace("__", "__v3__", 1)
    rep = runner.run(m, str(path), provider, a.provider, kind, rid, out_dir=ROOT / a.out if a.out else None, tau=tau, tau_source=src, final=a.final, repeat_reason=a.repeat_reason,
                     sleep=a.sleep, prices=prices, ledger_path=pathlib.Path(a.ledger) if a.ledger else None, v3=a.schema == "v3")
    mt = rep["metrics"]; c = mt["counts"]
    print(f"run {rid} [{kind}] on {m['name']} ({len(m['docs'])} docs)")
    print(f"  processed {c['processed']} + failed {c['failed']} + unsupported {c['unsupported']} = {c['manifest_total']}; reconciled={mt['reconciliation']['ok']}")
    print(f"  coverage {mt['processing_coverage']['rate']}  all-fields end-to-end {mt['all_fields']['end_to_end']}  review rate {mt['review']['review_rate']}  silent errors {mt['review']['silent_errors']}")
    if "evidence" in mt: print(f"  v3 states {mt['evidence']['states']}  (auto-accepted only when every value was verified against the document's own text)")
    print(f"  report: {(a.out if a.out and kind != 'live' else 'evals/m4/runs' if a.schema == 'v3' else 'evals/m1/runs')}/{rid}/report.md")
    return 0 if mt["reconciliation"]["ok"] else 2


def cmd_rescore(a):
    ok, msg = runner.rescore(ROOT / a.run_dir); print(msg); return 0 if ok else 1


def main(argv=None):
    ap = argparse.ArgumentParser(prog="evalkit"); sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("check", help="validate manifests: hashes, labels, disjoint splits, frozen hashes, held-out size").set_defaults(fn=cmd_check)
    r = sub.add_parser("run", help="run a provider over a manifest and score it"); r.set_defaults(fn=cmd_run)
    r.add_argument("--dataset", required=True, help="path to a manifest json"); r.add_argument("--provider", required=True, help="regex_baseline | oracle | name:model[,name:model...]")
    r.add_argument("--final", action="store_true", help="required for (and only for) the held-out set; recorded in the ledger"); r.add_argument("--repeat-reason")
    r.add_argument("--confirm-synthetic", action="store_true"); r.add_argument("--run-id"); r.add_argument("--out", help="run output directory (offline runs only; ignored for live runs). default evals/m1/runs")
    r.add_argument("--tau", type=float, help="auto-accept confidence floor (development runs only)"); r.add_argument("--sleep", type=float, default=7.0, help="seconds between live calls (free Gemini tier is 10 requests a minute)")
    r.add_argument("--ledger", help="alternative held-out ledger file (offline runs only; ignored for live runs)")
    r.add_argument("--prices", help="json {input_per_mtok_usd, output_per_mtok_usd}; omit and no cost is computed")
    r.add_argument("--schema", choices=["v2", "v3"], default="v2", help="v3: the M4 extraction path (text layer, strict schema, evidence checks); live pinned models only")
    s = sub.add_parser("rescore", help="recompute metrics from raw.jsonl + manifest and compare with the stored report"); s.add_argument("run_dir"); s.set_defaults(fn=cmd_rescore)
    a = ap.parse_args(argv)
    try: return a.fn(a)
    except SystemExit as e:
        if isinstance(e.code, str): print("REFUSED:", e.code, file=sys.stderr); return 2
        raise
