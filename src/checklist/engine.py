"""Deterministic checklist engine. No LLM here on purpose: rules must be auditable.
Input: client profile + list of classified docs. Output: complete / missing / unclear per rule."""
import yaml, json, pathlib, sys
ROOT = pathlib.Path(__file__).resolve().parents[2]

def load_rules(client_type):
    return yaml.safe_load((ROOT / "rules" / f"{client_type}.yaml").read_text())

def month_list(first, n):
    y, m = map(int, first.split("-")); out = []
    for _ in range(n):
        out.append(f"{y}-{m:02d}"); m += 1
        if m == 13: y, m = y + 1, 1
    return out

def applies(when, flags):
    return all(flags.get(k) == v for k, v in when.items())

def run(profile, docs):
    rules = load_rules(profile["client_type"]); flags = profile["flags"]; res = []
    items = list(rules["required"]) + [r for r in rules.get("conditional", []) if applies(r["when"], flags)]
    for r in items:
        have = [d for d in docs if d["doc_type"] in r["doc_types"]]
        status, detail = "complete", ""
        if r.get("coverage") == "monthly":
            need = month_list(profile["first_period"], profile["months"])
            got = {d.get("period") for d in have}
            gaps = [m for m in need if m not in got]
            if gaps: status, detail = "missing", "months missing: " + ", ".join(gaps)
        elif len(have) < r.get("min_count", 1):
            status, detail = "missing", "none received"
        if status == "complete" and "vat_number_present" in r.get("checks", []):
            bad = [d["file"] for d in have if "no_vat_number" in d.get("flags", [])]
            if bad: status, detail = "unclear", "no VAT number visible on: " + ", ".join(bad)
        dups = [d["file"] for d in have if any(f.startswith("duplicate_of") for f in d.get("flags", []))]
        if dups and status == "complete": detail = "possible duplicates: " + ", ".join(dups)
        res.append(dict(rule=r["id"], label=r["label"], status=status, detail=detail, severity=r["severity"], source=r["source"]))
    return res

if __name__ == "__main__":
    for cdir in sorted((ROOT / "data" / "synthetic_clients").iterdir()):
        profile = json.loads((cdir / "profile.json").read_text())
        exp = json.loads((cdir / "expected.json").read_text())
        out = run(profile, exp["present"])
        bad = [o for o in out if o["status"] != "complete" or o["detail"]]
        print(f"{cdir.name:6} {profile['client_type']:15} -> " + ("ALL COMPLETE" if not bad else "; ".join(f"{o['rule']}:{o['status']} ({o['detail']})" for o in bad)))
