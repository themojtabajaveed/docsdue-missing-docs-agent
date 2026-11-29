# Evaluation report: regression_v1 / regex_baseline

> **OFFLINE REGEX BASELINE. This is not an AI model and says nothing about LLM accuracy; it is a floor and a harness check.**

- Run `regression_v1__regex_baseline` at 2026-10-11T18:45:23+00:00; code commit `5f739c3f8a`
- Dataset `regression_v1` (regression), manifest v1, content sha256 `caa3da41b0ee426c`, **53 documents**, synthetic only, client `Evalset Client (SYNTHETIC)`, period 2025-04-06 to 2026-04-05
- Labels: legacy_by_construction: labels written by scripts/generate_evalset.py (seed 2026) in M0 and left unchanged. Not independently reviewed
- Provider `regex_baseline`, model IDs `None`; prompt v2 (system prompt sha256 `9dbd44ffa056d093`)
- Auto-accept confidence floor 0.6 (provisional_default_unset)

## Accounting (every document is in exactly one bucket)

- Manifest total **53** = processed **35** + failed **18** + unsupported **0**. Reconciled: **YES** (processed 35 + failed 18 + unsupported 0 = 53 vs manifest total 53)
- Expected extractable: 53; processing coverage (processed / expected extractable): **66.0%** (35/53) (95% CI 53-77%)
- Expected unsupported: 0; refused for the expected reason: **0**; not refused or wrong reason: **0**
- Failure and refusal reasons: `{'failed': {'schema_invalid': 10, 'provider_cannot_take_input': 8}}`

## Field accuracy

End-to-end divides by all expected-extractable documents (a failure counts as wrong). Conditional divides by processed documents only.

| field | correct | end-to-end | conditional | correct value | wrong value | hallucinated | missed | correct null | no prediction |
|---|---|---|---|---|---|---|---|---|---|
| doc_type | 35 | 66.0% (95% CI 53-77%) | 100.0% | 35 | 0 | 0 | 0 | 0 | 18 |
| date | 21 | 39.6% (95% CI 28-53%) | 60.0% | 21 | 0 | 0 | 14 | 0 | 18 |
| total | 27 | 50.9% (95% CI 38-64%) | 77.1% | 27 | 0 | 0 | 8 | 0 | 18 |
| counterparty | 35 | 66.0% (95% CI 53-77%) | 100.0% | 35 | 0 | 0 | 0 | 0 | 18 |
| counterparty_as_printed | 35 | 66.0% (95% CI 53-77%) | 100.0% | 35 | 0 | 0 | 0 | 0 | 18 |

**All four fields correct:** 20/53 end-to-end = **37.7%** (95% CI 26-51%); conditional on processed = 57.1%.

## Issue detection (wrong year / wrong client / not a business document)

Rows are the true issue, columns the predicted one (from the rule check on the extraction).

| true \ predicted | none | wrong_year | wrong_client | not_a_business_doc | no_prediction |
|---|---|---|---|---|---|
| none | 23 | 0 | 0 | 0 | 14 |
| wrong_year | 0 | 6 | 0 | 0 | 0 |
| wrong_client | 0 | 0 | 6 | 0 | 0 |
| not_a_business_doc | 0 | 0 | 0 | 0 | 4 |

| class | TP | predicted | truth | precision | recall (end-to-end) | recall (conditional) |
|---|---|---|---|---|---|---|
| none | 23 | 23 | 37 | 100.0% | 62.2% | 100.0% |
| wrong_year | 6 | 6 | 6 | 100.0% | 100.0% | 100.0% |
| wrong_client | 6 | 6 | 6 | 100.0% | 100.0% | 100.0% |
| not_a_business_doc | 0 | 0 | 4 | n/a | 0.0% | n/a |

- Real problem called fine (safety-relevant): **0/12** = 0.0% of processed problem documents
- False alarm (fine document flagged): 0/23 = 0.0%

## Review load and silent errors

- Auto-accepted: **8**; sent to a person: **45**; review rate **84.9%**
- Silent errors (auto-accepted but wrong): **0** = 0.0% of auto-accepted, 0.0% of all documents
- Definition: auto-accepted = processed, doc_type not 'other', date/total/counterparty all non-null, issue check says none, min confidence >= tau; everything else (incl. failures and refusals) goes to a person. silent error = auto-accepted but any field wrong or issue wrong

## Latency, tokens, cost

- Latency over 45 provider calls: p50 0.0 ms, p95 0.1 ms, max 0.6 ms
- Tokens over 0/45 calls that reported usage: 0 in, 0 out
- Cost: not computed. no prices supplied: cost not computed (nothing is invented)

## By category

| category | n | processed | failed | unsupported | all fields correct | accuracy (end-to-end) |
|---|---|---|---|---|---|---|
| british_text_date | 7 | 7 | 0 | 0 | 0 | 0.0% |
| clean | 20 | 20 | 0 | 0 | 20 | 100.0% |
| clean_img | 4 | 0 | 4 | 0 | 0 | 0.0% |
| junk | 4 | 0 | 4 | 0 | 0 | 0.0% |
| numeric_date | 7 | 7 | 0 | 0 | 0 | 0.0% |
| ocr_noise | 7 | 1 | 6 | 0 | 0 | 0.0% |
| ocr_noise_img | 4 | 0 | 4 | 0 | 0 | 0.0% |

## Failures and refusals (18)

- `reg-doc23_sales_invoice_ocr_noise` [ocr_noise] failed: schema_invalid - doc_type 'sales_inv0ice' not in vocabulary
- `reg-doc24_purchase_invoice_ocr_noise` [ocr_noise] failed: schema_invalid - doc_type 'purchase_inv0ice' not in vocabulary
- `reg-doc26_sales_invoice_ocr_noise` [ocr_noise] failed: schema_invalid - doc_type 'sales_inv0ice' not in vocabulary
- `reg-doc27_purchase_invoice_ocr_noise` [ocr_noise] failed: schema_invalid - doc_type 'purcha5e_invoice' not in vocabulary
- `reg-doc28_purchase_receipt_ocr_noise` [ocr_noise] failed: schema_invalid - doc_type 'purcha5e_receipt' not in vocabulary
- `reg-doc29_sales_invoice_ocr_noise` [ocr_noise] failed: schema_invalid - doc_type 'sales_inv0ice' not in vocabulary
- `reg-doc30_sales_invoice_clean_img` [clean_img] failed: provider_cannot_take_input - provider 'regex_baseline' does not accept image/png; nothing was sent
- `reg-doc31_purchase_invoice_clean_img` [clean_img] failed: provider_cannot_take_input - provider 'regex_baseline' does not accept image/png; nothing was sent
- `reg-doc32_purchase_receipt_ocr_noise_img` [ocr_noise_img] failed: provider_cannot_take_input - provider 'regex_baseline' does not accept image/png; nothing was sent
- `reg-doc33_sales_invoice_ocr_noise_img` [ocr_noise_img] failed: provider_cannot_take_input - provider 'regex_baseline' does not accept image/png; nothing was sent
- `reg-doc34_purchase_invoice_ocr_noise_img` [ocr_noise_img] failed: provider_cannot_take_input - provider 'regex_baseline' does not accept image/png; nothing was sent
- `reg-doc35_purchase_receipt_ocr_noise_img` [ocr_noise_img] failed: provider_cannot_take_input - provider 'regex_baseline' does not accept image/png; nothing was sent
- `reg-doc36_sales_invoice_clean_img` [clean_img] failed: provider_cannot_take_input - provider 'regex_baseline' does not accept image/png; nothing was sent
- `reg-doc37_purchase_invoice_clean_img` [clean_img] failed: provider_cannot_take_input - provider 'regex_baseline' does not accept image/png; nothing was sent
- `reg-doc50_other_junk` [junk] failed: schema_invalid - doc_type 'takeaway_menu_-_mango_tree_thai_(syn)' not in vocabulary
- `reg-doc51_other_junk` [junk] failed: schema_invalid - doc_type 'hi,_are_we_still_on_for_thursday?_thanks,_sam_(synthetic_message)' not in vocabulary
- `reg-doc52_other_junk` [junk] failed: schema_invalid - doc_type 'holiday_booking_confirmation_-_costa_del_sol_(syn)' not in vocabulary
- `reg-doc53_other_junk` [junk] failed: schema_invalid - doc_type 'gym_membership_reminder_(syn)_-_personal' not in vocabulary

## Field errors (22; first 40, all are in report.json)

- `reg-doc09_sales_invoice_british_text_date` [british_text_date] date: missed, truth '2025-10-05', predicted None
- `reg-doc09_sales_invoice_british_text_date` [british_text_date] total: missed, truth 3136.52, predicted None
- `reg-doc10_purchase_invoice_british_text_date` [british_text_date] date: missed, truth '2025-10-19', predicted None
- `reg-doc10_purchase_invoice_british_text_date` [british_text_date] total: missed, truth 3198.91, predicted None
- `reg-doc11_purchase_receipt_british_text_date` [british_text_date] date: missed, truth '2026-03-02', predicted None
- `reg-doc11_purchase_receipt_british_text_date` [british_text_date] total: missed, truth 281.17, predicted None
- `reg-doc12_sales_invoice_british_text_date` [british_text_date] date: missed, truth '2025-05-25', predicted None
- `reg-doc12_sales_invoice_british_text_date` [british_text_date] total: missed, truth 1801.54, predicted None
- `reg-doc13_purchase_invoice_british_text_date` [british_text_date] date: missed, truth '2025-09-04', predicted None
- `reg-doc13_purchase_invoice_british_text_date` [british_text_date] total: missed, truth 1485.54, predicted None
- `reg-doc14_purchase_receipt_british_text_date` [british_text_date] date: missed, truth '2026-01-30', predicted None
- `reg-doc14_purchase_receipt_british_text_date` [british_text_date] total: missed, truth 1016.44, predicted None
- `reg-doc15_sales_invoice_british_text_date` [british_text_date] date: missed, truth '2025-10-15', predicted None
- `reg-doc15_sales_invoice_british_text_date` [british_text_date] total: missed, truth 1188.79, predicted None
- `reg-doc16_sales_invoice_numeric_date` [numeric_date] date: missed, truth '2025-05-26', predicted None
- `reg-doc17_purchase_invoice_numeric_date` [numeric_date] date: missed, truth '2025-06-08', predicted None
- `reg-doc18_purchase_receipt_numeric_date` [numeric_date] date: missed, truth '2025-12-17', predicted None
- `reg-doc19_sales_invoice_numeric_date` [numeric_date] date: missed, truth '2025-08-20', predicted None
- `reg-doc20_purchase_invoice_numeric_date` [numeric_date] date: missed, truth '2025-12-28', predicted None
- `reg-doc21_purchase_receipt_numeric_date` [numeric_date] date: missed, truth '2026-01-29', predicted None
- `reg-doc22_sales_invoice_numeric_date` [numeric_date] date: missed, truth '2025-05-05', predicted None
- `reg-doc25_purchase_receipt_ocr_noise` [ocr_noise] total: missed, truth 680.0, predicted None

## Issue errors (0)

- none

## Limits of this report

- Synthetic documents with labels written by the generator; no person has independently checked them (see docs/EVAL_LABELLING.md). Not evidence about real client documents.
- One run, one prompt, one model setting. Intervals are Wilson 95% for a fixed sample, not a guarantee for new data.
- Cost is only as good as the prices supplied; none are assumed.
