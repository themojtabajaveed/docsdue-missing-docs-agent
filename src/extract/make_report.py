"""Turn evals/report_*.json into a readable Markdown report (evals/REPORT.md) for the case study.
Rule: reports from the non-AI baseline are labelled BASELINE and never presented as AI accuracy."""
import json, pathlib
ROOT = pathlib.Path(__file__).resolve().parents[2]
rows = [json.loads(p.read_text()) for p in sorted((ROOT / "evals").glob("report_*.json"))]
pct = lambda x: "n/a" if x is None else f"{x*100:.0f}%"
out = ["# Eval report", "", "All documents are synthetic. 'Baseline' = a regex parser, not AI; it is the floor a real model must beat.", ""]
if not rows: out.append("_No reports yet. Run src/extract/run_eval.py._")
for r in rows:
    tag = "AI" if r["is_ai"] else "BASELINE (not AI)"
    out += [f"## {r['set']} set, inputs={r['inputs']}: {r['provider']} [{tag}]", f"- model: {r.get('model') or 'n/a'}, prompt {r['prompt_version']}, {r['docs']} documents", "",
            "| field | accuracy |", "|---|---|"] + [f"| {k} | {pct(v)} |" for k, v in r["field_accuracy"].items()]
    if r["issue_detection_accuracy"] is not None: out += ["", f"Issue detection (wrong year / wrong client / not a business doc): **{pct(r['issue_detection_accuracy'])}**"]
    out += ["", "| category | all fields correct | docs |", "|---|---|---|"] + [f"| {k} | {pct(v['accuracy'])} | {v['correct']}/{v['total']} |" for k, v in r["by_category"].items()]
    if r.get("answered_by"): out += ["", f"Answered by: {r['answered_by']}"]
    if r["failovers"]: out += ["", f"Provider failovers during run: {len(r['failovers'])}"]
    if r["errors"]: out += ["", f"<details><summary>{len(r['errors'])} errors / misses</summary>", ""] + [f"- {e}" for e in r["errors"][:80]] + ["", "</details>"]
    out.append("")
(ROOT / "evals" / "REPORT.md").write_text("\n".join(out)); print("wrote evals/REPORT.md", len(rows), "reports")

