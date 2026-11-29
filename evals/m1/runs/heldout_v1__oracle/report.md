# Evaluation report: heldout_v1 / oracle

> **HARNESS SELF-TEST WITH AN ORACLE PROVIDER. It returns the labels it is handed, so it tests the harness, not any model.**

- Run `heldout_v1__oracle` at 2026-10-12T18:32:01+00:00; code commit `a7d3dc97da`
- Dataset `heldout_v1` (heldout), manifest v2, content sha256 `1f9bc4406d6788e5`, **248 documents**, synthetic only, client `Harlow Heldout Services (SYNTHETIC)`, period 2025-04-06 to 2026-04-05
- Labels: generator_by_construction: labels are the values the generator wrote into each file. Not independently reviewed; see docs/EVAL_LABELLING.md
- Provider `oracle`, model IDs `oracle-v1`; prompt v2 (system prompt sha256 `9dbd44ffa056d093`)
- Auto-accept confidence floor 0.6 (provisional_default_unset)

## Accounting (every document is in exactly one bucket)

- Manifest total **248** = processed **228** + failed **0** + unsupported **20**. Reconciled: **YES** (processed 228 + failed 0 + unsupported 20 = 248 vs manifest total 248)
- Expected extractable: 228; processing coverage (processed / expected extractable): **100.0%** (228/228) (95% CI 98-100%)
- Expected unsupported: 20; refused for the expected reason: **20**; not refused or wrong reason: **0**
- Failure and refusal reasons: `{'unsupported': {'corrupt_file': 6, 'unsupported_type': 6, 'encrypted_pdf': 4, 'too_many_pages': 2, 'empty_file': 2}}`

## Field accuracy

End-to-end divides by all expected-extractable documents (a failure counts as wrong). Conditional divides by processed documents only.

| field | correct | end-to-end | conditional | correct value | wrong value | hallucinated | missed | correct null | no prediction |
|---|---|---|---|---|---|---|---|---|---|
| doc_type | 228 | 100.0% (95% CI 98-100%) | 100.0% | 228 | 0 | 0 | 0 | 0 | 0 |
| date | 228 | 100.0% (95% CI 98-100%) | 100.0% | 210 | 0 | 0 | 0 | 18 | 0 |
| total | 228 | 100.0% (95% CI 98-100%) | 100.0% | 210 | 0 | 0 | 0 | 18 | 0 |
| counterparty | 228 | 100.0% (95% CI 98-100%) | 100.0% | 219 | 0 | 0 | 0 | 9 | 0 |
| counterparty_as_printed | 216 | 94.7% (95% CI 91-97%) | 94.7% | 207 | 12 | 0 | 0 | 9 | 0 |

**All four fields correct:** 228/228 end-to-end = **100.0%** (95% CI 98-100%); conditional on processed = 100.0%.

## Issue detection (wrong year / wrong client / not a business document)

Rows are the true issue, columns the predicted one (from the rule check on the extraction).

| true \ predicted | none | wrong_year | wrong_client | not_a_business_doc | no_prediction |
|---|---|---|---|---|---|
| none | 194 | 0 | 0 | 0 | 0 |
| wrong_year | 0 | 12 | 0 | 0 | 0 |
| wrong_client | 0 | 0 | 12 | 0 | 0 |
| not_a_business_doc | 0 | 0 | 0 | 10 | 0 |

| class | TP | predicted | truth | precision | recall (end-to-end) | recall (conditional) |
|---|---|---|---|---|---|---|
| none | 194 | 194 | 194 | 100.0% | 100.0% | 100.0% |
| wrong_year | 12 | 12 | 12 | 100.0% | 100.0% | 100.0% |
| wrong_client | 12 | 12 | 12 | 100.0% | 100.0% | 100.0% |
| not_a_business_doc | 10 | 10 | 10 | 100.0% | 100.0% | 100.0% |

- Real problem called fine (safety-relevant): **0/34** = 0.0% of processed problem documents
- False alarm (fine document flagged): 0/194 = 0.0%

## Review load and silent errors

- Auto-accepted: **178**; sent to a person: **70**; review rate **28.2%**
- Silent errors (auto-accepted but wrong): **12** = 6.7% of auto-accepted, 4.8% of all documents
- Definition: auto-accepted = processed, doc_type not 'other', date/total/counterparty all non-null, issue check says none, min confidence >= tau; everything else (incl. failures and refusals) goes to a person. silent error = auto-accepted but any field wrong or issue wrong

## Latency, tokens, cost

- Latency over 228 provider calls: p50 0.0 ms, p95 0.1 ms, max 0.1 ms
- Tokens over 0/228 calls that reported usage: 0 in, 0 out
- Cost: not computed. no prices supplied: cost not computed (nothing is invented)

## By category

| category | n | processed | failed | unsupported | all fields correct | accuracy (end-to-end) |
|---|---|---|---|---|---|---|
| ambiguous_date | 12 | 12 | 0 | 0 | 12 | 100.0% |
| british_text | 16 | 16 | 0 | 0 | 16 | 100.0% |
| clean | 24 | 24 | 0 | 0 | 24 | 100.0% |
| junk | 10 | 10 | 0 | 0 | 10 | 100.0% |
| null_date | 8 | 8 | 0 | 0 | 8 | 100.0% |
| null_total | 8 | 8 | 0 | 0 | 8 | 100.0% |
| numeric_date | 16 | 16 | 0 | 0 | 16 | 100.0% |
| ocr_noise | 20 | 20 | 0 | 0 | 20 | 100.0% |
| pdf_multipage | 14 | 14 | 0 | 0 | 14 | 100.0% |
| pdf_scanned | 16 | 16 | 0 | 0 | 16 | 100.0% |
| pdf_text | 20 | 20 | 0 | 0 | 20 | 100.0% |
| photo_jpeg | 20 | 20 | 0 | 0 | 20 | 100.0% |
| photo_png | 20 | 20 | 0 | 0 | 20 | 100.0% |
| unsupported | 20 | 0 | 0 | 20 | 0 | n/a |
| wrong_client | 12 | 12 | 0 | 0 | 12 | 100.0% |
| wrong_year | 12 | 12 | 0 | 0 | 12 | 100.0% |

## Failures and refusals (20)

- `heldout-229` [unsupported] unsupported: corrupt_file - OSError: image file is truncated
- `heldout-230` [unsupported] unsupported: unsupported_type - signature b'PK\x03\x04'
- `heldout-231` [unsupported] unsupported: encrypted_pdf
- `heldout-232` [unsupported] unsupported: corrupt_file - PdfStreamError: Stream has ended unexpectedly
- `heldout-233` [unsupported] unsupported: unsupported_type - signature b'GIF8'
- `heldout-234` [unsupported] unsupported: too_many_pages - 21 pages > 20
- `heldout-235` [unsupported] unsupported: corrupt_file - OSError: image file is truncated (31 bytes not processed)
- `heldout-236` [unsupported] unsupported: encrypted_pdf
- `heldout-237` [unsupported] unsupported: unsupported_type - signature b'PK\x03\x04'
- `heldout-238` [unsupported] unsupported: empty_file
- `heldout-239` [unsupported] unsupported: corrupt_file - OSError: image file is truncated
- `heldout-240` [unsupported] unsupported: unsupported_type - signature b'PK\x03\x04'
- `heldout-241` [unsupported] unsupported: encrypted_pdf
- `heldout-242` [unsupported] unsupported: corrupt_file - PdfStreamError: Stream has ended unexpectedly
- `heldout-243` [unsupported] unsupported: unsupported_type - signature b'\x7fELF'
- `heldout-244` [unsupported] unsupported: too_many_pages - 21 pages > 20
- `heldout-245` [unsupported] unsupported: corrupt_file - OSError: image file is truncated (0 bytes not processed)
- `heldout-246` [unsupported] unsupported: encrypted_pdf
- `heldout-247` [unsupported] unsupported: unsupported_type - signature b'PK\x03\x04'
- `heldout-248` [unsupported] unsupported: empty_file

## Field errors (0; first 40, all are in report.json)

- none

## Issue errors (0)

- none

## Limits of this report

- Synthetic documents with labels written by the generator; no person has independently checked them (see docs/EVAL_LABELLING.md). Not evidence about real client documents.
- One run, one prompt, one model setting. Intervals are Wilson 95% for a fixed sample, not a guarantee for new data.
- Cost is only as good as the prices supplied; none are assumed.
