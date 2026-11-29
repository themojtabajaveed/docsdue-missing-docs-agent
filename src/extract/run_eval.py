"""DEPRECATED (M1): lossy accounting (denominators count only successful extractions; skipped images vanish). Use `make eval-live` / `python -m evalkit run` (see docs/milestones/M1.md).
Kept only so the committed M0-era reports remain reproducible.

Score an extractor against ground truth.
  python src/extract/run_eval.py --set clean|evalset --provider regex_baseline|gemini,gemini_backup,groq [--inputs text|png|pdf]
clean   = the 9-client pack (69 invoices/receipts, easy)
evalset = 53 harder labelled docs (date formats, OCR damage, images, wrong year, wrong client, junk)"""
import argparse, json, pathlib, sys, time, collections
ROOT = pathlib.Path(__file__).resolve().parents[2]
for sub in ("extract", ""): sys.path.insert(0, str(ROOT / "src" / sub) if sub else str(ROOT / "src"))
import re
from providers import get_chain, load_input; from prompt import SYSTEM, PROMPT_VERSION; import validate

def same_name(a, b):
    """Counterparty match ignoring case, punctuation and the synthetic '(SYN)' tag; legal suffix (Ltd/Limited) differences also ignored."""
    n = lambda s: re.sub(r"(ltd|limited|plc)$", "", validate.norm(s))
    return bool(a) and n(a) == n(b)

def items(a):
    if a.set == "clean":
        for cdir in sorted((ROOT / "data" / "synthetic_clients").iterdir()):
            for d in json.loads((cdir / "expected.json").read_text())["present"]:
                if "total" not in d: continue
                f = cdir / d["file"] if a.inputs == "text" else ROOT / "data" / "rendered" / cdir.name / (pathlib.Path(d["file"]).stem + "." + a.inputs)
                yield f, dict(doc_type=d["doc_type"], date=d["date"], total=d["total"], counterparty=d["supplier_or_customer"], issue="none", category="clean"), f"{cdir.name}/{d['file']}"
    else:
        lab = json.loads((ROOT / "data" / "evalset" / "labels.json").read_text())
        for d in lab["docs"]: yield ROOT / "data" / "evalset" / d["file"], d, d["file"]

def main():
    print("WARNING: src/extract/run_eval.py is deprecated and its accuracy accounting is lossy (docs/RISK_REGISTER.md R9). Use python -m evalkit run.", file=sys.stderr)
    ap = argparse.ArgumentParser(); ap.add_argument("--set", default="clean", choices=["clean", "evalset"]); ap.add_argument("--provider", default="regex_baseline")
    ap.add_argument("--inputs", default="text", choices=["text", "png", "pdf"]); ap.add_argument("--limit", type=int); ap.add_argument("--sleep", type=float, default=7.0, help="seconds between docs (free Gemini tier = 10 req/min)"); a = ap.parse_args()
    prov = get_chain(a.provider); F = ("doc_type", "date", "total", "counterparty")
    hit, tot = collections.Counter(), collections.Counter(); cat = collections.defaultdict(lambda: [0, 0]); iss = collections.Counter(); errors = []; skipped = []; n = 0; by = collections.Counter()
    client, period = "Evalset Client (SYNTHETIC)", ("2025-04-06", "2026-04-05")
    for f, truth, label in items(a):
        if a.limit and n >= a.limit: break
        n += 1
        try:
            text, img, mime = load_input(f)
            if img is not None and not getattr(prov, "supports_images", False):
                skipped.append(f"{label}: not evaluated (provider has no image support)"); continue   # not a wrong answer: leave out of every score
            got = json.loads(prov.extract(SYSTEM, text or "Extract the fields from the attached document.", img, mime))
        except Exception as e: errors.append(f"{label}: {type(e).__name__}: {str(e)[:300]}"); cat[truth["category"]][1] += 1; continue
        ok = {}
        for k in F:
            if truth[k] is None: continue
            ok[k] = (abs(got["total"] - truth["total"]) < 0.005 if got.get("total") is not None else False) if k == "total" else (same_name(got.get(k), truth[k]) if k == "counterparty" else got.get(k) == truth[k])
            tot[k] += 1; hit[k] += int(ok[k])
        allok = all(ok.values()); cat[truth["category"]][1] += 1; cat[truth["category"]][0] += int(allok)
        if a.set == "evalset":
            pred = validate.issues(got, client, period); iss[(truth["issue"], pred)] += 1
        by[getattr(prov, "last_used", None) or prov.name] += 1
        if not allok: errors.append(f"{label}: wrong " + "; ".join(f"{k} got={got.get(k)!r} want={truth[k]!r}" for k, v in ok.items() if not v))
        if "regex_baseline" not in a.provider: time.sleep(a.sleep if str(getattr(prov, "last_used", "gemini")).startswith("gemini") else 2)
    rep = dict(set=a.set, inputs=a.inputs, provider=prov.name, model=getattr(prov, "model", None), prompt_version=PROMPT_VERSION, docs=n,
               is_ai=("regex_baseline" not in prov.name),
               field_accuracy={k: round(hit[k] / tot[k], 3) if tot[k] else None for k in F},
               by_category={k: dict(correct=v[0], total=v[1], accuracy=round(v[0] / v[1], 3) if v[1] else None) for k, v in sorted(cat.items())},
               issue_confusion={f"{t}->{p}": c for (t, p), c in sorted(iss.items())},
               issue_detection_accuracy=round(sum(c for (t, p), c in iss.items() if t == p) / max(1, sum(iss.values())), 3) if iss else None,
               failovers=getattr(prov, "events", []), answered_by=dict(by), not_evaluated=skipped, errors=errors)
    safe = prov.name.replace("(", "_").replace(")", "").replace(",", "-"); out = ROOT / "evals" / f"report_{a.set}_{a.inputs}_{safe}_{PROMPT_VERSION}.json"
    out.write_text(json.dumps(rep, indent=2)); print(json.dumps({k: rep[k] for k in ("set", "provider", "docs", "field_accuracy", "issue_detection_accuracy")}, indent=2)); print("not_evaluated (no image support):", len(skipped)); print("by_category", json.dumps(rep["by_category"]))
main()


