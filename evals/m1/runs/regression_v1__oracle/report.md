# Evaluation report: regression_v1 / oracle

> **HARNESS SELF-TEST WITH AN ORACLE PROVIDER. It returns the labels it is handed, so it tests the harness, not any model.**

- Run `regression_v1__oracle` at 2026-10-11T18:45:24+00:00; code commit `5f739c3f8a`
- Dataset `regression_v1` (regression), manifest v1, content sha256 `caa3da41b0ee426c`, **53 documents**, synthetic only, client `Evalset Client (SYNTHETIC)`, period 2025-04-06 to 2026-04-05
- Labels: legacy_by_construction: labels written by scripts/generate_evalset.py (seed 2026) in M0 and left unchanged. Not independently reviewed
- Provider `oracle`, model IDs `oracle-v1`; prompt v2 (system prompt sha256 `9dbd44ffa056d093`)
- Auto-accept confidence floor 0.6 (provisional_default_unset)

## Accounting (every document is in exactly one bucket)

- Manifest total **53** = processed **53** + failed **0** + unsupported **0**. Reconciled: **YES** (processed 53 + failed 0 + unsupported 0 = 53 vs manifest total 53)
- Expected extractable: 53; processing coverage (processed / expected extractable): **100.0%** (53/53) (95% CI 93-100%)
- Expected unsupported: 0; refused for the expected reason: **0**; not refused or wrong reason: **0**
- Failure and refusal reasons: `{}`

## Field accuracy

End-to-end divides by all expected-extractable documents (a failure counts as wrong). Conditional divides by processed documents only.

| field | correct | end-to-end | conditional | correct value | wrong value | hallucinated | missed | correct null | no prediction |
|---|---|---|---|---|---|---|---|---|---|
| doc_type | 53 | 100.0% (95% CI 93-100%) | 100.0% | 53 | 0 | 0 | 0 | 0 | 0 |
| date | 53 | 100.0% (95% CI 93-100%) | 100.0% | 49 | 0 | 0 | 0 | 4 | 0 |
| total | 53 | 100.0% (95% CI 93-100%) | 100.0% | 49 | 0 | 0 | 0 | 4 | 0 |
| counterparty | 53 | 100.0% (95% CI 93-100%) | 100.0% | 49 | 0 | 0 | 0 | 4 | 0 |
| counterparty_as_printed | 50 | 94.3% (95% CI 85-98%) | 94.3% | 46 | 3 | 0 | 0 | 4 | 0 |

**All four fields correct:** 53/53 end-to-end = **100.0%** (95% CI 93-100%); conditional on processed = 100.0%.

## Issue detection (wrong year / wrong client / not a business document)

Rows are the true issue, columns the predicted one (from the rule check on the extraction).

| true \ predicted | none | wrong_year | wrong_client | not_a_business_doc | no_prediction |
|---|---|---|---|---|---|
| none | 37 | 0 | 0 | 0 | 0 |
| wrong_year | 0 | 6 | 0 | 0 | 0 |
| wrong_client | 0 | 0 | 6 | 0 | 0 |
| not_a_business_doc | 0 | 0 | 0 | 4 | 0 |

| class | TP | predicted | truth | precision | recall (end-to-end) | recall (conditional) |
|---|---|---|---|---|---|---|
| none | 37 | 37 | 37 | 100.0% | 100.0% | 100.0% |
| wrong_year | 6 | 6 | 6 | 100.0% | 100.0% | 100.0% |
| wrong_client | 6 | 6 | 6 | 100.0% | 100.0% | 100.0% |
| not_a_business_doc | 4 | 4 | 4 | 100.0% | 100.0% | 100.0% |

- Real problem called fine (safety-relevant): **0/16** = 0.0% of processed problem documents
- False alarm (fine document flagged): 0/37 = 0.0%

## Review load and silent errors

- Auto-accepted: **37**; sent to a person: **16**; review rate **30.2%**
- Silent errors (auto-accepted but wrong): **1** = 2.7% of auto-accepted, 1.9% of all documents
- Definition: auto-accepted = processed, doc_type not 'other', date/total/counterparty all non-null, issue check says none, min confidence >= tau; everything else (incl. failures and refusals) goes to a person. silent error = auto-accepted but any field wrong or issue wrong

## Latency, tokens, cost

- Latency over 53 provider calls: p50 0.0 ms, p95 0.2 ms, max 0.3 ms
- Tokens over 0/53 calls that reported usage: 0 in, 0 out
- Cost: not computed. no prices supplied: cost not computed (nothing is invented)

## By category

| category | n | processed | failed | unsupported | all fields correct | accuracy (end-to-end) |
|---|---|---|---|---|---|---|
| british_text_date | 7 | 7 | 0 | 0 | 7 | 100.0% |
| clean | 20 | 20 | 0 | 0 | 20 | 100.0% |
| clean_img | 4 | 4 | 0 | 0 | 4 | 100.0% |
| junk | 4 | 4 | 0 | 0 | 4 | 100.0% |
| numeric_date | 7 | 7 | 0 | 0 | 7 | 100.0% |
| ocr_noise | 7 | 7 | 0 | 0 | 7 | 100.0% |
| ocr_noise_img | 4 | 4 | 0 | 0 | 4 | 100.0% |

## Failures and refusals (0)

- none

## Field errors (0; first 40, all are in report.json)

- none

## Issue errors (0)

- none

## Limits of this report

- Synthetic documents with labels written by the generator; no person has independently checked them (see docs/EVAL_LABELLING.md). Not evidence about real client documents.
- One run, one prompt, one model setting. Intervals are Wilson 95% for a fixed sample, not a guarantee for new data.
- Cost is only as good as the prices supplied; none are assumed.
