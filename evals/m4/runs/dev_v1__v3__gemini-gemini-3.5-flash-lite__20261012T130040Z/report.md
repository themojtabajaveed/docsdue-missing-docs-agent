# Evaluation report: dev_v1 / gemini:gemini-3.5-flash-lite

> **LIVE PROVIDER RUN on synthetic documents.**

- Run `dev_v1__v3__gemini-gemini-3.5-flash-lite__20261012T130040Z` at 2026-10-12T13:00:41+00:00; code commit `1d9f758dc0`
- Dataset `dev_v1` (dev), manifest v1, content sha256 `7a159017f7ddee2c`, **126 documents**, synthetic only, client `Marlowe Dev Trading (SYNTHETIC)`, period 2025-04-06 to 2026-04-05
- Labels: generator_by_construction: labels are the values the generator wrote into each file. Not independently reviewed; see docs/EVAL_LABELLING.md
- Provider `gemini`, model IDs `gemini-3.5-flash-lite`; prompt v3 (system prompt sha256 `521f4938f1572046`)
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
| counterparty | 106 | 91.4% (95% CI 85-95%) | 91.4% | 102 | 8 | 2 | 0 | 4 | 0 |
| counterparty_as_printed | 114 | 98.3% (95% CI 94-100%) | 98.3% | 110 | 0 | 2 | 0 | 4 | 0 |

**All four fields correct:** 106/116 end-to-end = **91.4%** (95% CI 85-95%); conditional on processed = 91.4%.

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

- Auto-accepted: **12**; sent to a person: **114**; review rate **90.5%**
- Silent errors (auto-accepted but wrong): **0** = 0.0% of auto-accepted, 0.0% of all documents
- Definition: auto-accepted (v3) = every reported value verified against the document's own text (state 'extracted'), doc_type not 'other', issue check says none; confidence is not used. everything else (incl. failures and refusals) goes to a person. silent error = auto-accepted but any field wrong or issue wrong

## Latency, tokens, cost

- Latency over 116 provider calls: p50 1709.2 ms, p95 3123.1 ms, max 24412.4 ms
- Tokens over 116/116 calls that reported usage: 96783 in, 37131 out
- Cost: not computed. no prices supplied: cost not computed (nothing is invented)

## By category

| category | n | processed | failed | unsupported | all fields correct | accuracy (end-to-end) |
|---|---|---|---|---|---|---|
| ambiguous_date | 6 | 6 | 0 | 0 | 6 | 100.0% |
| british_text | 8 | 8 | 0 | 0 | 8 | 100.0% |
| clean | 14 | 14 | 0 | 0 | 14 | 100.0% |
| junk | 6 | 6 | 0 | 0 | 4 | 66.7% |
| null_date | 4 | 4 | 0 | 0 | 4 | 100.0% |
| null_total | 4 | 4 | 0 | 0 | 4 | 100.0% |
| numeric_date | 8 | 8 | 0 | 0 | 8 | 100.0% |
| ocr_noise | 10 | 10 | 0 | 0 | 2 | 20.0% |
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

## Field errors (10; first 40, all are in report.json)

- `dev-031` [ocr_noise] counterparty: wrong_value, truth 'Elmstead Care (SYN)', predicted 'Elmstead Care (5YN)'
- `dev-032` [ocr_noise] counterparty: wrong_value, truth 'Linwood Print (SYN)', predicted 'Linwood Print (5YN)'
- `dev-033` [ocr_noise] counterparty: wrong_value, truth 'Wexley Packaging (SYN)', predicted 'Wex1ey Packaging (5YN)'
- `dev-034` [ocr_noise] counterparty: wrong_value, truth 'Brook & Hale (SYN)', predicted 'Brook & Ha1e (SYN)'
- `dev-036` [ocr_noise] counterparty: wrong_value, truth 'Halden Tools (SYN)', predicted 'Ha1den Tools (SYN)'
- `dev-038` [ocr_noise] counterparty: wrong_value, truth 'Ambrose Trade Supplies (SYN)', predicted 'Ambrose Trade Supp1ies (SYN)'
- `dev-039` [ocr_noise] counterparty: wrong_value, truth 'Corvin Stationery (SYN)', predicted 'Corvin 5tationery (SYN)'
- `dev-040` [ocr_noise] counterparty: wrong_value, truth 'Dunmore Lettings (SYN)', predicted 'Dunmore Lettings (5YN)'
- `dev-111` [junk] counterparty: hallucinated, truth None, predicted "Luigi's Corner"
- `dev-113` [junk] counterparty: hallucinated, truth None, predicted 'Odeon Riverside'

## Issue errors (0)

- none

## Limits of this report

- Synthetic documents with labels written by the generator; no person has independently checked them (see docs/EVAL_LABELLING.md). Not evidence about real client documents.
- One run, one prompt, one model setting. Intervals are Wilson 95% for a fixed sample, not a guarantee for new data.
- Cost is only as good as the prices supplied; none are assumed.
