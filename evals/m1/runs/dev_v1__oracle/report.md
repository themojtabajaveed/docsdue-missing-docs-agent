# Evaluation report: dev_v1 / oracle

> **HARNESS SELF-TEST WITH AN ORACLE PROVIDER. It returns the labels it is handed, so it tests the harness, not any model.**

- Run `dev_v1__oracle` at 2026-10-12T14:38:20+00:00; code commit `f59525c011`
- Dataset `dev_v1` (dev), manifest v2, content sha256 `d536dfea97925c08`, **126 documents**, synthetic only, client `Marlowe Dev Trading (SYNTHETIC)`, period 2025-04-06 to 2026-04-05
- Labels: generator_by_construction: labels are the values the generator wrote into each file. Not independently reviewed; see docs/EVAL_LABELLING.md
- Provider `oracle`, model IDs `oracle-v1`; prompt v2 (system prompt sha256 `9dbd44ffa056d093`)
- Auto-accept confidence floor 0.6 (provisional_default_unset)

## Accounting (every document is in exactly one bucket)

- Manifest total **126** = processed **116** + failed **0** + unsupported **10**. Reconciled: **YES** (processed 116 + failed 0 + unsupported 10 = 126 vs manifest total 126)
- Expected extractable: 116; processing coverage (processed / expected extractable): **100.0%** (116/116) (95% CI 97-100%)
- Expected unsupported: 10; refused for the expected reason: **10**; not refused or wrong reason: **0**
- Failure and refusal reasons: `{'unsupported': {'corrupt_file': 3, 'unsupported_type': 4, 'encrypted_pdf': 2, 'too_many_pages': 1}}`

## Field accuracy

End-to-end divides by all expected-extractable documents (a failure counts as wrong). Conditional divides by processed documents only.

| field | correct | end-to-end | conditional | correct value | wrong value | hallucinated | missed | correct null | no prediction |
|---|---|---|---|---|---|---|---|---|---|
| doc_type | 116 | 100.0% (95% CI 97-100%) | 100.0% | 116 | 0 | 0 | 0 | 0 | 0 |
| date | 116 | 100.0% (95% CI 97-100%) | 100.0% | 106 | 0 | 0 | 0 | 10 | 0 |
| total | 116 | 100.0% (95% CI 97-100%) | 100.0% | 106 | 0 | 0 | 0 | 10 | 0 |
| counterparty | 116 | 100.0% (95% CI 97-100%) | 100.0% | 112 | 0 | 0 | 0 | 4 | 0 |
| counterparty_as_printed | 108 | 93.1% (95% CI 87-96%) | 93.1% | 104 | 8 | 0 | 0 | 4 | 0 |

**All four fields correct:** 116/116 end-to-end = **100.0%** (95% CI 97-100%); conditional on processed = 100.0%.

## Issue detection (wrong year / wrong client / not a business document)

Rows are the true issue, columns the predicted one (from the rule check on the extraction).

| true \ predicted | none | wrong_year | wrong_client | not_a_business_doc | no_prediction |
|---|---|---|---|---|---|
| none | 98 | 0 | 0 | 0 | 0 |
| wrong_year | 0 | 6 | 0 | 0 | 0 |
| wrong_client | 0 | 0 | 6 | 0 | 0 |
| not_a_business_doc | 0 | 0 | 0 | 6 | 0 |

| class | TP | predicted | truth | precision | recall (end-to-end) | recall (conditional) |
|---|---|---|---|---|---|---|
| none | 98 | 98 | 98 | 100.0% | 100.0% | 100.0% |
| wrong_year | 6 | 6 | 6 | 100.0% | 100.0% | 100.0% |
| wrong_client | 6 | 6 | 6 | 100.0% | 100.0% | 100.0% |
| not_a_business_doc | 6 | 6 | 6 | 100.0% | 100.0% | 100.0% |

- Real problem called fine (safety-relevant): **0/18** = 0.0% of processed problem documents
- False alarm (fine document flagged): 0/98 = 0.0%

## Review load and silent errors

- Auto-accepted: **90**; sent to a person: **36**; review rate **28.6%**
- Silent errors (auto-accepted but wrong): **6** = 6.7% of auto-accepted, 4.8% of all documents
- Definition: auto-accepted = processed, doc_type not 'other', date/total/counterparty all non-null, issue check says none, min confidence >= tau; everything else (incl. failures and refusals) goes to a person. silent error = auto-accepted but any field wrong or issue wrong

## Latency, tokens, cost

- Latency over 116 provider calls: p50 0.0 ms, p95 0.1 ms, max 0.1 ms
- Tokens over 0/116 calls that reported usage: 0 in, 0 out
- Cost: not computed. no prices supplied: cost not computed (nothing is invented)

## By category

| category | n | processed | failed | unsupported | all fields correct | accuracy (end-to-end) |
|---|---|---|---|---|---|---|
| ambiguous_date | 6 | 6 | 0 | 0 | 6 | 100.0% |
| british_text | 8 | 8 | 0 | 0 | 8 | 100.0% |
| clean | 14 | 14 | 0 | 0 | 14 | 100.0% |
| junk | 6 | 6 | 0 | 0 | 6 | 100.0% |
| null_date | 4 | 4 | 0 | 0 | 4 | 100.0% |
| null_total | 4 | 4 | 0 | 0 | 4 | 100.0% |
| numeric_date | 8 | 8 | 0 | 0 | 8 | 100.0% |
| ocr_noise | 10 | 10 | 0 | 0 | 10 | 100.0% |
| pdf_multipage | 6 | 6 | 0 | 0 | 6 | 100.0% |
| pdf_scanned | 8 | 8 | 0 | 0 | 8 | 100.0% |
| pdf_text | 10 | 10 | 0 | 0 | 10 | 100.0% |
| photo_jpeg | 10 | 10 | 0 | 0 | 10 | 100.0% |
| photo_png | 10 | 10 | 0 | 0 | 10 | 100.0% |
| unsupported | 10 | 0 | 0 | 10 | 0 | n/a |
| wrong_client | 6 | 6 | 0 | 0 | 6 | 100.0% |
| wrong_year | 6 | 6 | 0 | 0 | 6 | 100.0% |

## Failures and refusals (10)

- `dev-117` [unsupported] unsupported: corrupt_file - OSError: image file is truncated
- `dev-118` [unsupported] unsupported: unsupported_type - signature b'PK\x03\x04'
- `dev-119` [unsupported] unsupported: encrypted_pdf
- `dev-120` [unsupported] unsupported: corrupt_file - PdfStreamError: Stream has ended unexpectedly
- `dev-121` [unsupported] unsupported: unsupported_type - signature b'GIF8'
- `dev-122` [unsupported] unsupported: too_many_pages - 21 pages > 20
- `dev-123` [unsupported] unsupported: corrupt_file - OSError: image file is truncated (30 bytes not processed)
- `dev-124` [unsupported] unsupported: encrypted_pdf
- `dev-125` [unsupported] unsupported: unsupported_type - signature b'PK\x03\x04'
- `dev-126` [unsupported] unsupported: unsupported_type - signature b'\x7fELF'

## Field errors (0; first 40, all are in report.json)

- none

## Issue errors (0)

- none

## Limits of this report

- Synthetic documents with labels written by the generator; no person has independently checked them (see docs/EVAL_LABELLING.md). Not evidence about real client documents.
- One run, one prompt, one model setting. Intervals are Wilson 95% for a fixed sample, not a guarantee for new data.
- Cost is only as good as the prices supplied; none are assumed.
