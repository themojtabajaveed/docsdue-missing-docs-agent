"""Human-readable report from a report dict. Presentation only: every number comes from metrics.score()."""
from . import metrics


def pct(x): return "n/a" if x is None else f"{x * 100:.1f}%"
def ci(x): return "" if not x else f" (95% CI {x[0] * 100:.0f}-{x[1] * 100:.0f}%)"


def to_markdown(rep, max_errors=40):
    meta, mt = rep["meta"], rep["metrics"]; ds, c = meta["dataset"], mt["counts"]
    kind = meta["evidence_kind"]
    banner = {"offline_baseline_not_ai": "OFFLINE REGEX BASELINE. This is not an AI model and says nothing about LLM accuracy; it is a floor and a harness check.",
              "harness_selftest_oracle": "HARNESS SELF-TEST WITH AN ORACLE PROVIDER. It returns the labels it is handed, so it tests the harness, not any model.",
              "live": "LIVE PROVIDER RUN on synthetic documents."}[kind]
    L = [f"# Evaluation report: {ds['name']} / {meta['provider_spec']}", "", f"> **{banner}**", "",
         f"- Run `{meta['run_id']}` at {meta['created_utc']}; code commit `{(meta['code']['commit'] or 'unknown')[:10]}`{' (working tree dirty)' if meta['code']['dirty'] else ''}",
         f"- Dataset `{ds['name']}` ({ds['split']}), manifest v{ds['manifest_version']}, content sha256 `{ds['content_sha256'][:16]}`, **{ds['samples']} documents**, synthetic only, client `{ds['client']}`, period {ds['period'][0]} to {ds['period'][1]}",
         f"- Labels: {ds['label_provenance']}",
         f"- Provider `{meta['provider_name']}`, model IDs `{meta['model_ids']}`; prompt {meta['prompt']['version']} (system prompt sha256 `{meta['prompt']['system_sha256'][:16]}`)",
         f"- Auto-accept confidence floor {meta['threshold']['auto_accept_min_confidence']} ({meta['threshold']['source']})", "",
         "## Accounting (every document is in exactly one bucket)", "",
         f"- Manifest total **{c['manifest_total']}** = processed **{c['processed']}** + failed **{c['failed']}** + unsupported **{c['unsupported']}**. Reconciled: **{'YES' if mt['reconciliation']['ok'] else 'NO'}** ({mt['reconciliation']['identity']})"]
    for p in mt["reconciliation"]["problems"]: L.append(f"  - PROBLEM: {p}")
    L += [f"- Expected extractable: {c['expected_extract']}; processing coverage (processed / expected extractable): **{pct(mt['processing_coverage']['rate'])}** ({mt['processing_coverage']['processed']}/{mt['processing_coverage']['of']}){ci(mt['processing_coverage']['ci95'])}",
          f"- Expected unsupported: {c['expected_unsupported']}; refused for the expected reason: **{c['expected_unsupported_handled_correctly']}**; not refused or wrong reason: **{c['expected_unsupported_not_refused_or_wrong_reason']}**",
          f"- Failure and refusal reasons: `{c['reasons']}`", "",
          "## Field accuracy", "", "End-to-end divides by all expected-extractable documents (a failure counts as wrong). Conditional divides by processed documents only.", "",
          "| field | correct | end-to-end | conditional | correct value | wrong value | hallucinated | missed | correct null | no prediction |", "|---|---|---|---|---|---|---|---|---|---|"]
    for f, v in mt["fields"].items():
        k = v["counts"]; L.append(f"| {f} | {v['correct']} | {pct(v['end_to_end'])}{ci(v['end_to_end_ci95'])} | {pct(v['conditional'])} | " + " | ".join(str(k[o]) for o in metrics.OUTCOMES) + " |")
    a = mt["all_fields"]
    L += ["", f"**All four fields correct:** {a['correct']}/{c['expected_extract']} end-to-end = **{pct(a['end_to_end'])}**{ci(a['end_to_end_ci95'])}; conditional on processed = {pct(a['conditional'])}.", "",
          "## Issue detection (wrong year / wrong client / not a business document)", "", "Rows are the true issue, columns the predicted one (from the rule check on the extraction).", "",
          "| true \\ predicted | " + " | ".join(list(metrics.ISSUE_CLASSES) + ["no_prediction"]) + " |", "|---|" + "---|" * (len(metrics.ISSUE_CLASSES) + 1)]
    for t, row in mt["issues"]["confusion"].items(): L.append(f"| {t} | " + " | ".join(str(row[k]) for k in list(metrics.ISSUE_CLASSES) + ["no_prediction"]) + " |")
    L += ["", "| class | TP | predicted | truth | precision | recall (end-to-end) | recall (conditional) |", "|---|---|---|---|---|---|---|"]
    for t, v in mt["issues"]["per_class"].items(): L.append(f"| {t} | {v['tp']} | {v['predicted']} | {v['truth']} | {pct(v['precision'])} | {pct(v['recall_end_to_end'])} | {pct(v['recall_conditional'])} |")
    im, fa = mt["issues"]["issue_missed_as_none"], mt["issues"]["false_alarm"]
    L += ["", f"- Real problem called fine (safety-relevant): **{im['count']}/{im['of']}** = {pct(im['rate'])} of processed problem documents", f"- False alarm (fine document flagged): {fa['count']}/{fa['of']} = {pct(fa['rate'])}", "",
          "## Review load and silent errors", "", f"- Auto-accepted: **{mt['review']['auto_accepted']}**; sent to a person: **{mt['review']['needs_review']}**; review rate **{pct(mt['review']['review_rate'])}**",
          f"- Silent errors (auto-accepted but wrong): **{mt['review']['silent_errors']}** = {pct(mt['review']['silent_error_rate_of_auto_accepted'])} of auto-accepted, {pct(mt['review']['silent_error_rate_of_all'])} of all documents",
          f"- Definition: {mt['review']['definition']}", ""]
    lt, tc = mt["latency"], mt["tokens_and_cost"]
    L += ["## Latency, tokens, cost", "", f"- Latency over {lt['n']} provider calls: p50 {lt['p50_ms']} ms, p95 {lt['p95_ms']} ms, max {lt['max_ms']} ms",
          f"- Tokens over {tc['calls_with_usage']}/{tc['calls']} calls that reported usage: {tc['input_tokens']} in, {tc['output_tokens']} out",
          f"- Cost: {'USD ' + str(tc['usd']) if tc['usd'] is not None else 'not computed'}. {tc['note']}", "", "## By category", "", "| category | n | processed | failed | unsupported | all fields correct | accuracy (end-to-end) |", "|---|---|---|---|---|---|---|"]
    for k, v in sorted(mt["by_category"].items()): L.append(f"| {k} | {v['n']} | {v['processed']} | {v['failed']} | {v['unsupported']} | {v['all_fields_correct']} | {pct(v['all_fields_accuracy_end_to_end'])} |")
    L += ["", f"## Failures and refusals ({len(mt['failures'])})", ""]
    L += [f"- `{x['id']}` [{x['category']}] {x['status']}: {x['reason']}" + (f" - {x['detail'][:140]}" if x["detail"] else "") for x in mt["failures"]] or ["- none"]
    L += ["", f"## Field errors ({len(mt['field_errors'])}; first {max_errors}, all are in report.json)", ""]
    L += [f"- `{e['id']}` [{e['category']}] {e['field']}: {e['outcome']}, truth {e['truth']!r}, predicted {e['predicted']!r}" for e in mt["field_errors"][:max_errors]] or ["- none"]
    L += ["", f"## Issue errors ({len(mt['issue_errors'])})", ""] + ([f"- `{e['id']}` [{e['category']}] truth {e['truth']}, predicted {e['predicted']}" for e in mt["issue_errors"][:max_errors]] or ["- none"])
    L += ["", "## Limits of this report", "", "- Synthetic documents with labels written by the generator; no person has independently checked them (see docs/EVAL_LABELLING.md). Not evidence about real client documents.",
          "- One run, one prompt, one model setting. Intervals are Wilson 95% for a fixed sample, not a guarantee for new data.", "- Cost is only as good as the prices supplied; none are assumed.", ""]
    return "\n".join(L)
