"""Score the checklist engine against labelled synthetic jobs (M5 decision 11). Deterministic and offline: no model, no database.

Each job is run in five configurations:
  reviewed_labelled   the default policy (a person accepts), extraction exactly as labelled, a reviewer who accepts every valid document for its
                      item and rejects every document of the item's type that is not valid, and the practitioner's recorded set confirmations
  reviewed_noisy      the same with M4-style extraction errors injected; the reviewer corrects the values of what they accept
  before_review_noisy the default policy before anyone has reviewed: what would be chased right after processing (reported, not gated)
  auto_labelled       the practice's automatic-acceptance policy on, labelled extraction (reported, not gated: the policy is off by default)
  auto_noisy          the policy on, with injected errors including checked-but-wrong values (R39) (reported, not gated)
The GATE (brief M5; decision 11) is evaluated on the two reviewed configurations: precision and recall of 'missing' at least 0.95 and zero false
completes. A false complete is any item the engine calls complete whose expected label is not 'present', or that rests on a document that is not
valid evidence for it. It is also counted, and shown, for every other configuration."""
import argparse, datetime as dt, hashlib, json, pathlib, sys
from . import engine as E, template as T
from .periods import Range

ROOT = pathlib.Path(__file__).resolve().parents[2]
DATA = ROOT / "data" / "checklist_eval"
RUNS = ROOT / "evals" / "m5" / "runs"
LEDGER = ROOT / "evals" / "m5" / "heldout_ledger.json"
CONFIGS = ("reviewed_labelled", "reviewed_noisy", "before_review_noisy", "auto_labelled", "auto_noisy")
GATED = ("reviewed_labelled", "reviewed_noisy")
GATE = {"missing_precision_min": 0.95, "missing_recall_min": 0.95, "false_complete_max": 0}
PRED = ("complete", "missing", "unclear", "not_applicable", "waived")
TRUTH = ("present", "missing", "not_applicable", "unknown")


def _field(f):
    return E.Field(f["status"], dt.date.fromisoformat(f["date"]) if f.get("date") else None,
                   tuple(dt.date.fromisoformat(a) for a in f.get("alternatives", [])), None, None, f.get("text"))


def item_types(t):
    return {i["key"]: set(i.get("doc_types", [])) for i in t.items}


def build_job(t, j, config):
    """The engine input for one job in one configuration."""
    noisy = config.endswith("_noisy")
    reviewed = config.startswith("reviewed")
    auto = config.startswith("auto")
    types = item_types(t)
    docs, links, seq = [], [], 0
    for d in j["documents"]:
        x = d["noisy"] if noisy else d["clean"]
        fields = {k: _field(v) for k, v in x["fields"].items()}
        state, typ = x["extraction_state"], x["doc_type"]
        if reviewed and d["upload_state"] == "clean" and d["valid_for"]:
            # the reviewer opened the file: they correct what the reader got wrong before accepting it
            fields = {k: _field({**v, "status": "corrected"}) for k, v in d["clean"]["fields"].items()}
            state, typ = "reviewed", d["truth"]["doc_type"]
        docs.append(E.Document(d["id"], d["filename"], d["upload_state"], state, typ, fields, None, d.get("duplicate_of")))
        if reviewed and d["upload_state"] == "clean":
            for u in d["valid_for"]:
                seq += 1; links.append(E.Link(u, d["id"], "accept", t.item_sha(u.split("@")[0]), "checked against the file", "reviewer", seq))
            for k, ts in types.items():
                if d["truth"]["doc_type"] in ts and not any(u.split("@")[0] == k for u in d["valid_for"]):
                    for u in [x for x in j["expected"] if x.split("@")[0] == k]:
                        seq += 1; links.append(E.Link(u, d["id"], "reject", t.item_sha(k), "not valid for this item", "reviewer", seq))
    decisions = []
    if not config.startswith("before_review"):
        for x in j["practitioner_decisions"]:
            seq += 1; decisions.append(E.Decision(x["item"], x["action"], t.item_sha(x["item"]), "the practitioner confirmed the set", "practitioner", seq))
    p = Range(dt.date.fromisoformat(j["period"]["start"]), dt.date.fromisoformat(j["period"]["end"]))
    return E.Job(p, (j["client"],), j["facts"], tuple(docs), tuple(links), tuple(decisions), auto)


def score(t, dataset, config):
    conf = {tr: {pr: 0 for pr in PRED} for tr in TRUTH}
    errors, false_complete, unknown_violations = [], [], []
    for j in dataset["jobs"]:
        r = E.evaluate(t, build_job(t, j, config))
        valid = {d["id"]: set(d["valid_for"]) for d in j["documents"]}
        got = {i["key"]: i for i in r["items"]}
        for key, truth in j["expected"].items():
            it = got.get(key)
            if it is None: errors.append({"job": j["id"], "item": key, "problem": "item missing from result"}); continue
            pr = it["state"]; conf[truth][pr] += 1
            bad_ev = [e["document"] for e in it["evidence"] if key not in valid.get(e["document"], set())]
            if pr == "complete" and (truth != "present" or bad_ev):
                false_complete.append({"job": j["id"], "item": key, "truth": truth, "evidence_not_valid": bad_ev, "reasons": it["reasons"]})
            if truth == "unknown" and pr != "unclear": unknown_violations.append({"job": j["id"], "item": key, "predicted": pr})
            if (pr == "missing") != (truth == "missing"):
                errors.append({"job": j["id"], "item": key, "truth": truth, "predicted": pr, "reasons": it["reasons"],
                               "candidates": [c["problems"] for c in it["candidates"]][:4]})
    tp = conf["missing"]["missing"]
    pred_missing = sum(conf[tr]["missing"] for tr in TRUTH)
    truth_missing = sum(conf["missing"].values())
    n = sum(sum(v.values()) for v in conf.values())
    present_or_missing = sum(conf["present"].values()) + truth_missing
    return {"config": config, "items": n, "confusion": conf,
            "missing": {"true_positive": tp, "predicted": pred_missing, "expected": truth_missing,
                        "precision": round(tp / pred_missing, 4) if pred_missing else None, "recall": round(tp / truth_missing, 4) if truth_missing else None},
            "false_complete": len(false_complete), "false_complete_cases": false_complete[:50],
            "unknown_not_unclear": len(unknown_violations), "unknown_not_unclear_cases": unknown_violations[:20],
            "not_applicable_correct": conf["not_applicable"]["not_applicable"], "not_applicable_expected": sum(conf["not_applicable"].values()),
            "unclear_rate": round((conf["present"]["unclear"] + conf["missing"]["unclear"]) / present_or_missing, 4) if present_or_missing else None,
            "complete_rate_of_present": round(conf["present"]["complete"] / sum(conf["present"].values()), 4) if sum(conf["present"].values()) else None,
            "missing_decision_errors": errors[:60]}


def gate(results):
    out = {"rule": GATE, "gated_configs": list(GATED), "checks": []}
    for c in GATED:
        r = results[c]
        for name, ok in ((f"{c}: missing precision >= 0.95", r["missing"]["precision"] is not None and r["missing"]["precision"] >= 0.95),
                         (f"{c}: missing recall >= 0.95", r["missing"]["recall"] is not None and r["missing"]["recall"] >= 0.95),
                         (f"{c}: zero false completes", r["false_complete"] == 0),
                         (f"{c}: every unanswered question stays unclear", r["unknown_not_unclear"] == 0)):
            out["checks"].append({"check": name, "ok": ok})
    out["passed"] = all(c["ok"] for c in out["checks"])
    return out


def run(name, final=False, repeat_reason=None, out_root=None):
    path = DATA / f"{name}.json"
    ds = json.loads(path.read_text())
    sha = hashlib.sha256(json.dumps(ds["jobs"], sort_keys=True, separators=(",", ":")).encode()).hexdigest()
    frozen = json.loads((DATA / "FROZEN.json").read_text())["content_sha256"]
    if frozen.get(name) != sha: raise SystemExit(f"REFUSED: {name} does not match data/checklist_eval/FROZEN.json")
    if name.startswith("heldout") and not final: raise SystemExit("REFUSED: the held-out set runs only with --final (once; see evals/m5/heldout_ledger.json)")
    if final and not name.startswith("heldout"): raise SystemExit("REFUSED: --final is for the held-out set")
    t = T.builtins()[ds["template"]]
    led = json.loads(LEDGER.read_text()) if LEDGER.exists() else {"entries": []}
    if final:
        prior = [e for e in led["entries"] if e["dataset"] == name and e["engine_sha256"] == engine_sha()]
        if prior and not repeat_reason: raise SystemExit(f"REFUSED: {name} was already run with this engine ({prior[0]['run_id']}); a repeat needs --repeat-reason")
    results = {c: score(t, ds, c) for c in CONFIGS}
    g = gate(results)
    run_id = f"{name}__{engine_sha()[:12]}"
    meta = {"run_id": run_id, "dataset": name, "dataset_sha256": sha, "template": t.key, "template_sha256": t.sha256, "engine_version": E.ENGINE_VERSION,
            "engine_sha256": engine_sha(), "jobs": len(ds["jobs"]), "noise_injected": ds["noise_injected"], "label_provenance": ds["label_provenance"],
            "final": final, "repeat_reason": repeat_reason, "created_utc": dt.datetime.now(dt.timezone.utc).replace(microsecond=0).isoformat()}
    rep = {"meta": meta, "gate": g, "results": results}
    d = (pathlib.Path(out_root) if out_root else RUNS) / run_id
    d.mkdir(parents=True, exist_ok=True)
    (d / "report.json").write_text(json.dumps(rep, indent=1, sort_keys=True) + "\n")
    (d / "report.md").write_text(markdown(rep))
    if final and out_root is None:
        led["entries"].append({"run_id": run_id, "dataset": name, "dataset_sha256": sha, "engine_sha256": engine_sha(), "gate_passed": g["passed"],
                               "created_utc": meta["created_utc"], "repeat_reason": repeat_reason})
        LEDGER.parent.mkdir(parents=True, exist_ok=True); LEDGER.write_text(json.dumps(led, indent=1, sort_keys=True) + "\n")
    return d, rep


def engine_sha():
    """Identity of the decision code and the built-in templates (a change makes a new run, and a new held-out look)."""
    h = hashlib.sha256()
    for p in sorted([*(ROOT / "src" / "requirements").glob("*.py"), *(ROOT / "src" / "requirements" / "templates").glob("*.yaml")]):
        if p.name in ("evalset.py", "ops.py", "store.py"): continue
        h.update(p.name.encode()); h.update(p.read_bytes())
    return h.hexdigest()


def markdown(rep):
    m, g, R = rep["meta"], rep["gate"], rep["results"]
    L = [f"# Checklist evaluation: {m['dataset']}", "", "> Synthetic VAT-quarter jobs; labels written by the generator, not reviewed by a person (R23). Engine only: no model, no database.", "",
         f"- Run `{m['run_id']}` at {m['created_utc']}; engine {m['engine_version']} (code sha256 `{m['engine_sha256'][:16]}`), template `{m['template']}` (`{m['template_sha256'][:16]}`)",
         f"- Dataset `{m['dataset']}` sha256 `{m['dataset_sha256'][:16]}`, {m['jobs']} jobs; final (held-out) run: {m['final']}",
         f"- Injected extraction errors (noisy configurations): {m['noise_injected']}", "",
         f"## Gate: {'PASS' if g['passed'] else 'FAIL'}", "", "Precision and recall of 'missing' at least 0.95 and zero false completes, on the configurations where people review (the default policy).", ""]
    L += [f"- {'PASS' if c['ok'] else 'FAIL'}: {c['check']}" for c in g["checks"]]
    L += ["", "## Every configuration", "", "| configuration | items | missing precision | missing recall | false completes | unanswered not unclear | unclear rate | present that are complete |", "|---|---|---|---|---|---|---|---|"]
    for c in CONFIGS:
        r = R[c]
        L.append(f"| {c}{' (gated)' if c in GATED else ''} | {r['items']} | {r['missing']['precision']} ({r['missing']['true_positive']}/{r['missing']['predicted']}) | "
                 f"{r['missing']['recall']} ({r['missing']['true_positive']}/{r['missing']['expected']}) | {r['false_complete']} | {r['unknown_not_unclear']} | {r['unclear_rate']} | {r['complete_rate_of_present']} |")
    L += ["", "Unclear is never complete: it sends the item to a person instead of chasing the client. A high unclear rate is review work, not an error; a false complete is the error that matters.", ""]
    for c in CONFIGS:
        r = R[c]
        L += [f"### {c}", "", "| expected \\ engine | " + " | ".join(PRED) + " |", "|---|" + "---|" * len(PRED)]
        L += [f"| {tr} | " + " | ".join(str(r["confusion"][tr][p]) for p in PRED) + " |" for tr in TRUTH]
        if r["false_complete_cases"]: L += ["", "False completes:"] + [f"- {x['job']} {x['item']}: expected {x['truth']}, evidence not valid {x['evidence_not_valid']}" for x in r["false_complete_cases"][:20]]
        if r["missing_decision_errors"]:
            L += ["", f"Missing-decision disagreements (first {min(15, len(r['missing_decision_errors']))}):"]
            L += [f"- {x['job']} {x['item']}: expected {x.get('truth')}, engine {x.get('predicted')} {x.get('reasons')}" for x in r["missing_decision_errors"][:15]]
        L.append("")
    L += ["## Limits", "", "- Synthetic jobs from one generator; labels by construction. A real practice's documents and a real reviewer's mistakes are not modelled.",
          "- The reviewed configurations assume a reviewer who decides every document correctly: they test the engine's logic given correct human decisions, not the reviewer.",
          "- The noisy configurations use error rates chosen for this test, not measured on real documents."]
    return "\n".join(L) + "\n"


def main(argv=None):
    ap = argparse.ArgumentParser(prog="requirements.evalset")
    ap.add_argument("cmd", choices=["run"]); ap.add_argument("--set", required=True, choices=["dev_v1", "heldout_v1"])
    ap.add_argument("--final", action="store_true"); ap.add_argument("--repeat-reason")
    a = ap.parse_args(argv)
    d, rep = run(a.set, a.final, a.repeat_reason)
    for c in CONFIGS:
        r = rep["results"][c]
        print(f"  {c:20} missing p={r['missing']['precision']} r={r['missing']['recall']}  false_complete={r['false_complete']}  unclear_rate={r['unclear_rate']}")
    print(f"gate: {'PASS' if rep['gate']['passed'] else 'FAIL'}   report: {d.relative_to(ROOT)}/report.md")
    return 0 if rep["gate"]["passed"] else 1


if __name__ == "__main__": sys.exit(main())
