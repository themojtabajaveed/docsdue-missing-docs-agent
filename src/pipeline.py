"""End-to-end pipeline for one client folder: documents -> extraction -> checklist -> chase draft (for human approval).
This is the command n8n calls. Usage:
  python src/pipeline.py data/synthetic_clients/vat02 [--provider regex_baseline|gemini,gemini_backup,groq]
Writes outputs/<client_id>.json. Never sends anything."""
import argparse, json, pathlib, sys, hashlib, re
ROOT = pathlib.Path(__file__).resolve().parents[1]
for sub in ("checklist", "chase", "extract"): sys.path.insert(0, str(ROOT / "src" / sub))
sys.path.insert(0, str(ROOT / "src" / "companies_house")); sys.path.insert(0, str(ROOT / "src"))
import engine, chase, ch, os
from evalkit.schema import parse_reply                                   # the same strict v2 validation the evaluation uses (R3)
from providers import get_chain, load_input
from prompt import SYSTEM

def process(client_dir, provider="regex_baseline"):
    d = pathlib.Path(client_dir); profile = json.loads((d / "profile.json").read_text()); prov = get_chain(provider)
    docs, seen, audit = [], {}, []
    if profile.get("company_number") and os.environ.get("CH_API_KEY"):      # optional: real accounting period from Companies House
        try: profile = ch.apply_to_profile(profile, ch.summarise(ch.fetch_company(profile["company_number"])))
        except ch.CompaniesHouseError as e: audit.append(dict(step="companies_house", error=str(e)))
    for f in sorted(d.iterdir()):
        if f.name in ("profile.json", "expected.json"): continue          # ground truth is never an input
        if f.name.startswith("bank_") and f.suffix == ".csv":
            docs.append(dict(file=f.name, doc_type="bank_statement", period=re.search(r"(\d{4}-\d{2})", f.name).group(1), flags=[])); continue
        text, img, mime = load_input(f)
        try: raw = prov.extract(SYSTEM, text or "Extract the fields from the attached document.", img, mime)
        except Exception as e: audit.append(dict(file=f.name, error=str(e)[:200])); docs.append(dict(file=f.name, doc_type="other", flags=["extraction_failed"])); continue
        parsed = parse_reply(raw)
        if parsed.value is None:                                          # an invalid reply never reaches the checklist: the file goes to review (R3)
            audit.append(dict(file=f.name, error=f"{parsed.error}: {parsed.detail}"[:200]))
            docs.append(dict(file=f.name, doc_type="other", flags=["needs_review:" + parsed.error])); continue
        got = parsed.value
        flags = []
        if got["doc_type"].endswith("invoice") and not got.get("vat_number_present") and profile["client_type"] == "vat_quarterly": flags.append("no_vat_number")
        key = hashlib.sha1(re.sub(r"\s+", " ", text or "").encode()).hexdigest()
        if text and key in seen: flags.append("duplicate_of:" + seen[key])
        elif text: seen[key] = f.name
        low = [k for k, v in (got.get("confidence") or {}).items() if v < 0.6]
        if low: flags.append("low_confidence:" + ",".join(low))
        docs.append(dict(file=f.name, doc_type=got.get("doc_type"), date=got.get("date"), total=got.get("total"), flags=flags))
    results = engine.run(profile, docs)
    dr = chase.draft(profile["name"], profile["client_type"], results)
    out = dict(synthetic=True, client_id=profile["id"], name=profile["name"], client_type=profile["client_type"], provider=prov.name,
               documents=len(docs), checklist=results, chase_draft=dr, chase_status="awaiting_human_approval" if dr else "nothing_to_chase",
               failovers=getattr(prov, "events", []), errors=audit)
    (ROOT / "outputs").mkdir(exist_ok=True); (ROOT / "outputs" / f"{profile['id']}.json").write_text(json.dumps(out, indent=2))
    return out

if __name__ == "__main__":
    ap = argparse.ArgumentParser(); ap.add_argument("client_dir"); ap.add_argument("--provider", default="regex_baseline"); a = ap.parse_args()
    o = process(a.client_dir, a.provider); print(json.dumps({k: o[k] for k in ("client_id", "chase_status", "documents")}))
