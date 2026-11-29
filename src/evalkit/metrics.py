"""Scoring. Pure functions: manifest + per-document result rows in, report dict out. No I/O, no provider, no network.

The one rule: every document in the manifest ends in exactly one status (processed | failed | unsupported), and every rate states its denominator.
  - end-to-end rates divide by ALL documents expected to be extractable, so a failure counts against the system, never out of the sample.
  - conditional rates divide by processed documents only. They answer "when it answered, how good was it?" and are never the headline alone.
Field outcome for one document and one field (truth vs prediction):
  correct_value   both present and equal         correct_null  both null            no_prediction  document failed or was refused
  wrong_value     both present, different        hallucinated  truth null, answered missed         truth present, answered null
"""
import math
import validate                      # src/validate.py, put on sys.path by evalkit/__init__
from . import schema

FIELDS = ("doc_type", "date", "total", "counterparty")
OUTCOMES = ("correct_value", "wrong_value", "hallucinated", "missed", "correct_null", "no_prediction")
CORRECT = ("correct_value", "correct_null")
ISSUE_CLASSES = ("none", "wrong_year", "wrong_client", "not_a_business_doc")
DEFAULT_TAU = 0.6                    # provisional auto-accept confidence floor; NOT tuned (see evals/m1/thresholds.json)
SCHEMA_VERSION = 1


def rate(k, n): return None if not n else round(k / n, 4)


def wilson(k, n, z=1.96):
    """95% Wilson score interval for k successes in n trials. A small-sample reminder, not a guarantee."""
    if not n: return None
    p = k / n; d = 1 + z * z / n; c = p + z * z / (2 * n); h = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n))
    return [round(max(0.0, (c - h) / d), 4), round(min(1.0, (c + h) / d), 4)]


def percentile(sorted_vals, p):
    """Nearest-rank percentile (deterministic, no interpolation)."""
    if not sorted_vals: return None
    return sorted_vals[max(0, math.ceil(p / 100 * len(sorted_vals)) - 1)]


def norm_name(s): return " ".join(str(s).split()).casefold()


def field_outcome(field, truth, pred, answered=True):
    if not answered: return "no_prediction"
    if truth is None: return "correct_null" if pred is None else "hallucinated"
    if pred is None: return "missed"
    if field == "total": same = abs(float(pred) - float(truth)) < 0.005
    elif field == "counterparty": same = norm_name(pred) == norm_name(truth)
    else: same = pred == truth
    return "correct_value" if same else "wrong_value"


def classify(row):
    """(status, reason, detail, prediction) for one result row. The ONLY place a status is decided, so rescoring cannot drift from the runner."""
    call = row.get("call")
    if call == "preflight_refused":
        pf = row.get("preflight") or {}; return "unsupported", pf.get("reason") or "unsupported_type", pf.get("detail", ""), None
    if call == "provider_cannot_take_input": return "failed", "provider_cannot_take_input", (row.get("error") or {}).get("message", ""), None
    if call == "exception":
        e = row.get("error") or {}; return "failed", e.get("class") or "other", e.get("message", ""), None
    if call == "ok":
        p = schema.parse_reply(row.get("raw_reply"))
        return ("processed", None, "", p.value) if p.value is not None else ("failed", p.error, p.detail, None)
    return "failed", "invalid_result_row", f"unknown call kind {call!r}", None


def min_confidence(pred):
    c = pred.get("confidence")
    if not isinstance(c, dict): return None
    vals = [c.get(k) for k in FIELDS]
    return None if any(v is None for v in vals) else min(vals)       # a missing confidence is never read as high confidence


def auto_accept(pred, issue_pred, tau):
    """Would the system let this document through without a person looking? Deliberately conservative."""
    if pred is None or issue_pred != "none" or pred.get("doc_type") in (None, "other"): return False
    if any(pred.get(k) is None for k in ("date", "total", "counterparty")): return False
    mc = min_confidence(pred)
    return mc is not None and mc >= tau


def score(m, rows, tau=DEFAULT_TAU, prices=None):
    docs, client, period = m["docs"], m["client"], tuple(m["period"])
    problems, by_id = [], {}
    ids = {d["id"] for d in docs}
    for r in rows:
        i = r.get("id")
        if i in by_id: problems.append(f"duplicate result row for {i}")
        elif i not in ids: problems.append(f"result row for a document not in the manifest: {i}")
        else: by_id[i] = r
    per, field_counts = [], {f: dict.fromkeys(OUTCOMES, 0) for f in FIELDS}
    printed_counts = dict.fromkeys(OUTCOMES, 0); vat = dict(correct=0, wrong=0)
    confusion = {t: dict.fromkeys(ISSUE_CLASSES + ("no_prediction",), 0) for t in ISSUE_CLASSES}
    for d in docs:
        row = by_id.get(d["id"])
        if row is None:
            problems.append(f"no result row for {d['id']}"); row = dict(call="exception", error=dict(**{"class": "no_result_row"}, message="the run produced no row for this document"))
        sent = row.get("sent_sha256")
        if sent is not None and sent != d["sha256"]: problems.append(f"{d['id']}: bytes handed to the provider (sha256 {sent[:12]}) differ from the manifest ({d['sha256'][:12]})")
        status, reason, detail, pred = classify(row)
        rec = dict(id=d["id"], category=d["category"], expected=d["expected_outcome"], status=status, reason=reason, detail=detail, auto_accepted=False, silent_error=False)
        if d["expected_outcome"] == "extract":
            lab, answered = d["labels"], status == "processed"
            rec["outcomes"] = {f: field_outcome(f, lab[f], (pred or {}).get(f), answered) for f in FIELDS}
            for f in FIELDS: field_counts[f][rec["outcomes"][f]] += 1
            printed = d.get("counterparty_printed", lab["counterparty"])
            printed_counts[field_outcome("counterparty", printed, (pred or {}).get("counterparty"), answered)] += 1
            if answered and "vat_number_present" in lab and "vat_number_present" in pred: vat["correct" if pred["vat_number_present"] == lab["vat_number_present"] else "wrong"] += 1
            truth_issue = lab["issue"]
            issue_pred = validate.issues(pred, client, period) if answered else None
            confusion[truth_issue][issue_pred or "no_prediction"] += 1
            rec.update(issue_truth=truth_issue, issue_pred=issue_pred, all_fields_correct=all(o in CORRECT for o in rec["outcomes"].values()))
            rec["ambiguous"] = bool(d.get("flags", {}).get("ambiguous_fields"))
            v3 = row.get("v3")
            accepted = (v3 is not None and v3.get("state") == "extracted" and issue_pred == "none" and (pred or {}).get("doc_type") not in (None, "other")) if v3 is not None \
                else auto_accept(pred, issue_pred, tau)                 # v3 (M4): only deterministic evidence verification accepts; confidence is never used
            if v3 is not None: rec["v3_state"] = v3.get("state")          # an invalid v3 reply is already a failed row (its scoring view fails the v2 parse)
            if answered and accepted:
                rec["auto_accepted"] = True
                # founder rule (M1 review): a document whose own content is ambiguous is "unclear" and must never be auto-completed, even if the model's reading happens to match the label
                rec["silent_error"] = (not rec["all_fields_correct"]) or issue_pred != truth_issue or rec["ambiguous"]
            rec["field_errors"] = [dict(field=f, outcome=o, truth=lab[f], predicted=(pred or {}).get(f)) for f, o in rec["outcomes"].items() if o in ("wrong_value", "hallucinated", "missed")]
        else:
            rec["unsupported_reason_expected"] = d.get("unsupported_reason")
        per.append(rec)

    n_total = len(docs)
    ext = [r for r in per if r["expected"] == "extract"]; uns = [r for r in per if r["expected"] == "unsupported"]
    n_ext, n_proc = len(ext), sum(r["status"] == "processed" for r in ext)
    statuses = {s: sum(r["status"] == s for r in per) for s in ("processed", "failed", "unsupported")}
    if sum(statuses.values()) != n_total: problems.append("status counts do not sum to the manifest total")   # unreachable by construction; asserted anyway
    reasons = {}
    for r in per:
        if r["status"] != "processed": reasons.setdefault(r["status"], {}); reasons[r["status"]][r["reason"]] = reasons[r["status"]].get(r["reason"], 0) + 1

    def acc(counts):
        k = counts["correct_value"] + counts["correct_null"]       # failures are never correct, so the same numerator serves both denominators
        return dict(correct=k, end_to_end=rate(k, n_ext), end_to_end_ci95=wilson(k, n_ext), conditional=rate(k, n_proc), conditional_ci95=wilson(k, n_proc))
    fields = {}
    for f in FIELDS:
        c = field_counts[f]
        truth_null = sum(1 for d in docs if d["expected_outcome"] == "extract" and d["labels"][f] is None)
        fields[f] = dict(counts=c, n_truth_null=truth_null, n_truth_value=n_ext - truth_null, **acc(c),
                         hallucination_rate_conditional=rate(c["hallucinated"], sum(1 for r, d in zip(per, docs) if d["expected_outcome"] == "extract" and r["status"] == "processed" and d["labels"][f] is None)))
    fields["counterparty_as_printed"] = dict(counts=printed_counts, **acc(printed_counts),
                                             note="truth = the string actually printed in the file where it differs from the label (OCR-damaged supplier names); secondary view, the label-based row is primary")
    allok = sum(r.get("all_fields_correct", False) for r in ext)
    all_fields = dict(correct=allok, end_to_end=rate(allok, n_ext), end_to_end_ci95=wilson(allok, n_ext), conditional=rate(allok, n_proc), conditional_ci95=wilson(allok, n_proc))

    issues = {}
    for c in ISSUE_CLASSES:
        tp = confusion[c][c]; pred_c = sum(confusion[t][c] for t in ISSUE_CLASSES); truth_c = sum(confusion[c].values()); truth_c_proc = truth_c - confusion[c]["no_prediction"]
        issues[c] = dict(tp=tp, predicted=pred_c, truth=truth_c, precision=rate(tp, pred_c), recall_end_to_end=rate(tp, truth_c), recall_conditional=rate(tp, truth_c_proc))
    bad_proc = sum(sum(v for k, v in confusion[t].items() if k != "no_prediction") for t in ISSUE_CLASSES if t != "none")
    missed_none = sum(confusion[t]["none"] for t in ISSUE_CLASSES if t != "none")
    false_alarm = sum(v for k, v in confusion["none"].items() if k not in ("none", "no_prediction"))
    good_proc = sum(v for k, v in confusion["none"].items() if k != "no_prediction")
    issue_summary = dict(confusion=confusion, per_class=issues,
                         accuracy_conditional=rate(sum(confusion[c][c] for c in ISSUE_CLASSES), n_proc), accuracy_end_to_end=rate(sum(confusion[c][c] for c in ISSUE_CLASSES), n_ext),
                         issue_missed_as_none=dict(count=missed_none, of=bad_proc, rate=rate(missed_none, bad_proc), note="a document with a real problem (wrong year/client/not a business doc) that the system called fine; processed documents only"),
                         false_alarm=dict(count=false_alarm, of=good_proc, rate=rate(false_alarm, good_proc)))

    acc_n = sum(r["auto_accepted"] for r in per); silent = sum(r["silent_error"] for r in per)
    v3_rows = [by_id[d["id"]] for d in docs if d["id"] in by_id and by_id[d["id"]].get("v3")]
    evidence = None
    if v3_rows:
        st = {}; fst = {}; flags = {}
        for r in v3_rows:
            st[r["v3"]["state"]] = st.get(r["v3"]["state"], 0) + 1
            for name, f in (r["v3"].get("fields") or {}).items():
                fst.setdefault(name, {}); fst[name][f["status"]] = fst[name].get(f["status"], 0) + 1
                for fl in f["flags"]: flags[fl] = flags.get(fl, 0) + 1
        evidence = dict(documents=len(v3_rows), states=st, field_statuses=fst, flags=dict(sorted(flags.items(), key=lambda kv: -kv[1])),
                        auto_accepted_ids=sorted(r["id"] for r in per if r["auto_accepted"]),
                        rule="a value is verified only if its quote is on the cited page of the document's own text, contains the value, and the value reads one way")
    amb = [r for r in per if r.get("ambiguous")]
    review = dict(tau=tau, auto_accepted=acc_n, ambiguous_unclear=dict(docs=len(amb), auto_accepted=sum(r["auto_accepted"] for r in amb), rule="documents flagged ambiguous in the manifest are 'unclear': auto-accepting one counts as a silent error even if the value matches"), needs_review=n_total - acc_n, review_rate=rate(n_total - acc_n, n_total), silent_errors=silent,
                  silent_error_rate_of_auto_accepted=rate(silent, acc_n), silent_error_rate_of_all=rate(silent, n_total),
                  definition=("auto-accepted (v3) = every reported value verified against the document's own text (state 'extracted'), doc_type not 'other', issue check says none; "
                              "confidence is not used. " if v3_rows else "auto-accepted = processed, doc_type not 'other', date/total/counterparty all non-null, issue check says none, min confidence >= tau; ")
                             + "everything else (incl. failures and refusals) goes to a person. silent error = auto-accepted but any field wrong or issue wrong")

    called = [by_id[d["id"]] for d in docs if d["id"] in by_id and by_id[d["id"]].get("latency_ms") is not None]      # one row per document: a duplicate row never adds latency, tokens or cost
    lat = sorted(r["latency_ms"] for r in called)
    latency = dict(n=len(lat), p50_ms=percentile(lat, 50), p95_ms=percentile(lat, 95), max_ms=lat[-1] if lat else None, mean_ms=round(sum(lat) / len(lat), 1) if lat else None)
    used = [r["usage"] for r in called if r.get("usage")]
    tin = sum(u.get("input_tokens") or 0 for u in used); tout = sum(u.get("output_tokens") or 0 for u in used)
    cost = dict(calls=len(called), calls_with_usage=len(used), input_tokens=tin, output_tokens=tout, usd=None, complete=len(used) == len(called) and len(called) > 0,
                note="no prices supplied: cost not computed (nothing is invented)")
    if prices:
        cost.update(usd=round(tin * prices["input_per_mtok_usd"] / 1e6 + tout * prices["output_per_mtok_usd"] / 1e6, 6), note="computed from the supplied prices over calls that reported usage" + ("" if cost["complete"] else "; INCOMPLETE: some calls reported no usage"))

    cats = {}
    for r in per:
        c = cats.setdefault(r["category"], dict(n=0, processed=0, failed=0, unsupported=0, all_fields_correct=0, expected_extract=0))
        c["n"] += 1; c[r["status"]] += 1; c["expected_extract"] += r["expected"] == "extract"; c["all_fields_correct"] += bool(r.get("all_fields_correct"))
    for c in cats.values(): c["all_fields_accuracy_end_to_end"] = rate(c["all_fields_correct"], c["expected_extract"])

    handled = sum(1 for r in uns if r["status"] == "unsupported" and r["reason"] == r["unsupported_reason_expected"])
    counts = dict(manifest_total=n_total, expected_extract=n_ext, expected_unsupported=len(uns), **statuses,
                  processed_of_expected_extract=n_proc, failed_of_expected_extract=sum(r["status"] == "failed" for r in ext),
                  unexpectedly_unsupported=sum(r["status"] == "unsupported" for r in ext),
                  expected_unsupported_handled_correctly=handled, expected_unsupported_not_refused_or_wrong_reason=len(uns) - handled, reasons=reasons)
    return dict(schema_version=SCHEMA_VERSION, counts=counts,
                reconciliation=dict(ok=not problems, problems=problems, identity=f"processed {statuses['processed']} + failed {statuses['failed']} + unsupported {statuses['unsupported']} = {sum(statuses.values())} vs manifest total {n_total}"),
                processing_coverage=dict(processed=n_proc, of=n_ext, rate=rate(n_proc, n_ext), ci95=wilson(n_proc, n_ext)),
                fields=fields, all_fields=all_fields, issues=issue_summary, review=review, **({"evidence": evidence} if evidence else {}), latency=latency, tokens_and_cost=cost, by_category=cats,
                failures=[dict(id=r["id"], category=r["category"], status=r["status"], reason=r["reason"], expected=r["expected"], detail=r["detail"]) for r in per if r["status"] != "processed"],
                field_errors=[dict(id=r["id"], category=r["category"], **e) for r in ext for e in r.get("field_errors", [])],
                issue_errors=[dict(id=r["id"], category=r["category"], truth=r["issue_truth"], predicted=r["issue_pred"]) for r in ext if r["status"] == "processed" and r["issue_truth"] != r["issue_pred"]],
                silent_error_ids=[r["id"] for r in per if r["silent_error"]])
