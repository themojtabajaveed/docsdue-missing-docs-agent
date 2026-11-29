"""Runner: hand every manifest document to a provider, record exactly what happened to each one, then score from that record.
Nothing is skipped silently: unsupported inputs, provider limits, timeouts, HTTP errors, malformed JSON and schema violations each become a row with a reason.
A run directory is written once and never overwritten: raw.jsonl (per-document record), run.json (what was run), report.json / report.md (scores)."""
import datetime as dt, hashlib, json, os, pathlib, platform, re, subprocess, sys, time
from . import ROOT, inputs, ledger, manifest, metrics
import prompt, providers

RUNS = ROOT / "evals" / "m1" / "runs"
THRESHOLDS = ROOT / "evals" / "m1" / "thresholds.json"
APPROVED = ROOT / "evals" / "m1" / "approved_providers.json"
OFFLINE_KINDS = {"regex_baseline": "offline_baseline_not_ai", "oracle": "harness_selftest_oracle"}
PROMPT_SHA256 = hashlib.sha256(prompt.SYSTEM.encode("utf-8")).hexdigest()
IMAGE_PROMPT = "Extract the fields from the attached document."
_SECRET_RES = [re.compile(p) for p in (r"(?i)\b(key|token|secret|password)=[^&\s\"']+", r"(?i)bearer\s+[A-Za-z0-9._\-]+", r"AIza[0-9A-Za-z_\-]{20,}", r"gsk_[A-Za-z0-9]{20,}", r"sk-[A-Za-z0-9_\-]{20,}")]


def scrub(s):
    """Remove anything that looks like a credential from text that will be written to disk, including the exact values of key-like env vars."""
    s = str(s)
    for r in _SECRET_RES: s = r.sub("[REDACTED]", s)
    for name, val in os.environ.items():
        if len(val) >= 8 and re.search(r"KEY|TOKEN|SECRET|PASSWORD", name): s = s.replace(val, "[REDACTED]")
    return s


def exc_class(e):
    """Name a failure by walking the cause chain, so a timeout wrapped in a RuntimeError is still a timeout."""
    chain, x = [], e
    while x is not None and len(chain) < 6: chain.append(x); x = x.__cause__ or x.__context__
    names = " ".join(type(c).__name__ for c in chain)
    if any(isinstance(c, providers.ProviderUnavailable) for c in chain): return "provider_unavailable"
    if any(isinstance(c, TimeoutError) for c in chain) or "Timeout" in names: return "timeout"
    if any(isinstance(c, providers.ProviderError) for c in chain) or "HTTPStatus" in names: return "http_error"
    if "Connect" in names or "Network" in names: return "network_error"
    if str(e).startswith("all providers failed"): return "all_providers_failed"
    return "other"


def load_thresholds(path=THRESHOLDS):
    p = pathlib.Path(path)
    if not p.exists(): return metrics.DEFAULT_TAU, "provisional_default_no_file"
    t = json.loads(p.read_text())
    if t.get("status") == "set_on_dev":
        if t.get("chosen_on") != "dev_v1": raise SystemExit("thresholds.json: a threshold may only be chosen on dev_v1")
        return float(t["auto_accept_min_confidence"]), "set_on_dev_v1"
    return float(t.get("auto_accept_min_confidence", metrics.DEFAULT_TAU)), "provisional_default_unset"


def check_provider_spec(spec, confirm_synthetic, approved_path=APPROVED):
    """Return the provider kind. Live providers need explicit confirmation that the data is synthetic, a pinned model, and a founder-approved name."""
    if spec in OFFLINE_KINDS: return OFFLINE_KINDS[spec]
    items = [i.strip() for i in spec.split(",")]
    if any(i.partition(":")[0] in OFFLINE_KINDS for i in items): raise SystemExit("offline providers cannot be mixed into a live chain")
    if not confirm_synthetic: raise SystemExit("refusing a live provider run: pass --confirm-synthetic (CONFIRM_SYNTHETIC=1) to state that every document in the dataset is synthetic")
    approved = json.loads(pathlib.Path(approved_path).read_text())["approved_for_synthetic_eval"] if pathlib.Path(approved_path).exists() else []
    for i in items:
        name, _, model = i.partition(":")
        if not model: raise SystemExit(f"'{i}': a live evaluation must pin an explicit model (name:model); silent auto-selection is not allowed")
        if name not in approved: raise SystemExit(f"provider '{name}' is not in evals/m1/approved_providers.json (approved: {approved}). Adding a provider there is a founder decision")
    return "live"


def build_provider(spec, m):
    if spec == "regex_baseline": return providers.RegexBaseline()
    if spec == "oracle":
        from .oracle import Oracle
        return Oracle(m)
    try: return providers.get_chain(spec)
    except KeyError as e: raise SystemExit(f"missing credential: environment variable {e.args[0]} is not set (name only; values are never printed)")


def _reset_usage(provider):
    for p in [provider, *getattr(provider, "providers", [])]:
        try: p.last_usage = None
        except AttributeError: pass            # FallbackChain.last_usage is a read-only view of its children


def run_one(d, provider, root, live_sleep=0.0):
    data = (pathlib.Path(root) / d["path"]).read_bytes()
    pf = inputs.check_bytes(data)
    row = dict(id=d["id"], call=None, preflight=dict(ok=pf.ok, modality=pf.modality, mime=pf.mime, pages=pf.pages, reason=pf.reason, detail=pf.detail),
               sent_sha256=None, bytes_sent=None, mime_sent=None, raw_reply=None, error=None, latency_ms=None, usage=None, events=[], provider_used=None)
    if not pf.ok: row["call"] = "preflight_refused"; return row
    if pf.modality == "text": text, image, mime = data.decode("utf-8"), None, None; sent = text.encode("utf-8")
    else: text, image, mime, sent = IMAGE_PROMPT, data, pf.mime, data
    if image is not None and not provider.supports_mime(mime):
        row.update(call="provider_cannot_take_input", error=dict(**{"class": "provider_cannot_take_input"}, type="Unsupported", message=f"provider '{provider.name}' does not accept {mime}; nothing was sent"))
        return row
    row.update(sent_sha256=manifest.sha256_bytes(sent), bytes_sent=len(sent), mime_sent=mime or "text/plain")
    _reset_usage(provider); n_events = len(getattr(provider, "events", []))
    t0 = time.perf_counter()
    try:
        raw = provider.extract(prompt.SYSTEM, text, image, mime)
        if isinstance(raw, str): row.update(call="ok", raw_reply=raw)
        else: row.update(call="exception", error=dict(**{"class": "non_text_reply"}, type=type(raw).__name__, message=f"provider returned {type(raw).__name__}, not text"))
    except Exception as e:                                              # any failure is data, not a crash
        row.update(call="exception", error={"class": exc_class(e), "type": type(e).__name__, "message": scrub(e)[:500], "http_status": getattr(e, "status", None)})
    row["latency_ms"] = round((time.perf_counter() - t0) * 1000, 1)
    if row["call"] == "ok":
        u = getattr(provider, "last_usage", None); row["usage"] = dict(u) if u else None
        row["provider_used"] = getattr(provider, "last_used", None) or provider.name
    row["events"] = json.loads(scrub(json.dumps(getattr(provider, "events", [])[n_events:])))
    if live_sleep: time.sleep(live_sleep)
    return row


def _git():
    try:
        sha = subprocess.run(["git", "rev-parse", "HEAD"], cwd=ROOT, capture_output=True, text=True, check=True).stdout.strip()
        ignore = [f":(exclude){x}" for x in ("artifacts", "evals/m1/runs", "evals/m1/snapshots", "evals/m1/heldout_ledger.json", "evals/m1/legacy_eval_hashes.json")]   # generated evidence is not code
        dirty = bool(subprocess.run(["git", "status", "--porcelain", "--", ".", *ignore], cwd=ROOT, capture_output=True, text=True, check=True).stdout.strip())
        return dict(commit=sha, dirty=dirty)
    except Exception: return dict(commit=None, dirty=None)


def make_meta(m, dataset_path, spec, kind, provider, run_id, tau, tau_source, final, repeat_reason):
    return dict(run_id=run_id, created_utc=dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds"), evidence_kind=kind,
                provider_spec=spec, provider_name=provider.name, model_ids=getattr(provider, "model", None),
                prompt=dict(version=prompt.PROMPT_VERSION, system_sha256=PROMPT_SHA256),
                dataset=dict(name=m["name"], split=m["split"], manifest_path=str(dataset_path), manifest_version=m["manifest_version"], content_sha256=m["content_sha256"],
                             samples=len(m["docs"]), client=m["client"], period=m["period"], label_provenance=m["label_provenance"], synthetic=m["synthetic"]),
                threshold=dict(auto_accept_min_confidence=tau, source=tau_source), final=final, repeat_reason=repeat_reason,
                code=_git(), python=platform.python_version())


def check_live_dataset(m, dataset_path):
    """A live provider may only be given a frozen manifest from data/eval/manifests: the file must live there, be listed in FROZEN.json and match its pinned
    content hash, and every document path must stay inside data/. A manifest that merely declares "synthetic": true is not enough."""
    mdir = manifest.MANIFEST_DIR.resolve()
    path = pathlib.Path(dataset_path); path = (path if path.is_absolute() else ROOT / path).resolve()
    if path.parent != mdir: raise SystemExit(f"live runs accept only manifests under {mdir}; got {dataset_path}")
    frozen = json.loads((mdir / "FROZEN.json").read_text())["content_sha256"] if (mdir / "FROZEN.json").exists() else {}
    if m["name"] not in frozen or path.stem != m["name"]: raise SystemExit(f"manifest '{m['name']}' ({path.name}) is not a frozen manifest listed in FROZEN.json; live runs are refused")
    if frozen[m["name"]] != m["content_sha256"] or manifest.content_sha256(m["docs"]) != m["content_sha256"]:
        raise SystemExit(f"manifest '{m['name']}' does not match its frozen content hash in FROZEN.json; live runs are refused")
    data_root = (ROOT / "data").resolve()
    for d in m["docs"]:
        if not (ROOT / d["path"]).resolve().is_relative_to(data_root): raise SystemExit(f"{d['id']}: path {d['path']} leaves data/; live runs are refused")


_RUN_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,150}$")


def run(m, dataset_path, provider, spec, kind, run_id, out_dir=None, root=ROOT, tau=None, tau_source=None, final=False, repeat_reason=None, sleep=0.0, prices=None,
        ledger_path=None, log=print, v3=False):
    """Execute and score one run. Returns the report. Raises SystemExit before any call if the manifest is invalid or a guard refuses the run.
    Live runs always write to the committed runs directory and held-out ledger: out_dir and ledger_path are ignored for them (module globals RUNS and
    ledger.LEDGER are the only way to relocate them, which tests do with monkeypatch), so a live held-out look cannot be hidden by pointing elsewhere."""
    from . import report as report_mod
    if not _RUN_ID.match(run_id): raise SystemExit(f"run id {run_id!r} is not a plain file name")
    if kind == "live":
        for name, val in (("out_dir", out_dir), ("ledger_path", ledger_path)):
            if val is not None: print(f"NOTE: {name} is ignored for live runs; results go to the committed evals/m1 locations", file=sys.stderr)
        out_dir, ledger_path = (v3mod().RUNS if v3 else RUNS), ledger.LEDGER
        check_live_dataset(m, dataset_path)
        root = ROOT
    else:
        out_dir = RUNS if out_dir is None else out_dir; ledger_path = ledger.LEDGER if ledger_path is None else ledger_path
    probs = manifest.validate(m, root=root)
    if probs: raise SystemExit("manifest invalid, nothing was run:\n  " + "\n  ".join(probs[:15]))
    if (m["split"] == "heldout") != final: raise SystemExit(f"split '{m['split']}': held-out sets run only with --final, and --final is only for the held-out set")
    if tau is None: tau, tau_source = load_thresholds()
    elif final: raise SystemExit("--tau cannot be set on a held-out run: thresholds are chosen on the development set only")
    prev, psha = [], (v3mod().p3.PROMPT_SHA256 if v3 else PROMPT_SHA256)
    if final: prev = ledger.check(ledger_path, m["content_sha256"], spec, psha, repeat_reason, deterministic_offline=kind != "live")
    run_dir = pathlib.Path(out_dir) / run_id
    if run_dir.exists(): raise SystemExit(f"{run_dir} already exists; a run directory is written once and never overwritten")
    run_dir.mkdir(parents=True)
    meta = make_meta(m, dataset_path, spec, kind, provider, run_id, tau, tau_source, final, repeat_reason); meta["prices"] = prices
    rows = []
    with (run_dir / "raw.jsonl").open("w") as f:
        for i, d in enumerate(m["docs"], 1):
            row = (v3mod().run_one if v3 else run_one)(d, provider, root, sleep if kind == "live" else 0.0)
            rows.append(row); f.write(json.dumps(row, sort_keys=True, ensure_ascii=False) + "\n"); f.flush()
            if kind == "live" and i % 10 == 0: log(f"  {i}/{len(m['docs'])} documents")
    if v3: meta.update(v3mod().meta_extra(provider))
    (run_dir / "run.json").write_text(json.dumps(meta, indent=1, sort_keys=True) + "\n")
    rep = dict(meta=meta, metrics=metrics.score(m, rows, tau, prices))
    (run_dir / "report.json").write_text(json.dumps(rep, indent=1, sort_keys=True, ensure_ascii=False) + "\n")
    (run_dir / "report.md").write_text(report_mod.to_markdown(rep))
    if final:
        mt = rep["metrics"]
        ledger.record(ledger_path, ledger.entry(run_id, m["content_sha256"], spec, meta["model_ids"], psha, kind, repeat_reason, prev,
                                               dict(all_fields_end_to_end=mt["all_fields"]["end_to_end"], coverage=mt["processing_coverage"]["rate"], samples=len(m["docs"]))))
    return rep


def v3mod():
    from . import v3
    return v3


def rescore(run_dir, root=ROOT):
    """Recompute the metrics from raw.jsonl and the manifest alone (no provider, no network) and compare with the stored report. Returns (ok, message)."""
    run_dir = pathlib.Path(run_dir)
    meta = json.loads((run_dir / "run.json").read_text()); stored = json.loads((run_dir / "report.json").read_text())
    m = manifest.load(pathlib.Path(root) / meta["dataset"]["manifest_path"])
    if m["content_sha256"] != meta["dataset"]["content_sha256"]:
        # a reviewed relabel archives the earlier manifest under its own hash; a run is always rescored against the labels it was made on
        old = pathlib.Path(root) / "data" / "eval" / "manifests" / "history" / f"{m['name']}@{meta['dataset']['content_sha256'][:16]}.json"
        m = manifest.load(old) if old.is_file() else None
        if m is None or manifest.content_sha256(m["docs"]) != meta["dataset"]["content_sha256"]:
            return False, "the manifest changed since this run was made (content_sha256 differs, and no archived manifest has the run's hash)"
    rows = [json.loads(l) for l in (run_dir / "raw.jsonl").read_text().splitlines() if l.strip()]
    fresh = metrics.score(m, rows, meta["threshold"]["auto_accept_min_confidence"], meta.get("prices"))
    if json.loads(json.dumps(fresh, sort_keys=True)) == json.loads(json.dumps(stored["metrics"], sort_keys=True)): return True, f"IDENTICAL: metrics recomputed from {len(rows)} raw rows equal the stored report"
    diff = [k for k in fresh if json.loads(json.dumps(fresh[k], sort_keys=True)) != json.loads(json.dumps(stored["metrics"].get(k), sort_keys=True))]
    return False, "DIFFERENT in: " + ", ".join(diff)
