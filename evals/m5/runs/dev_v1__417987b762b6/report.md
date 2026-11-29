# Checklist evaluation: dev_v1

> Synthetic VAT-quarter jobs; labels written by the generator, not reviewed by a person (R23). Engine only: no model, no database.

- Run `dev_v1__417987b762b6` at 2026-10-12T19:08:08+00:00; engine m5.1 (code sha256 `417987b762b6240d`), template `vat_quarterly` (`3a45c22bf430a509`)
- Dataset `dev_v1` sha256 `f496a2f8085aa308`, 40 jobs; final (held-out) run: False
- Injected extraction errors (noisy configurations): {'checked_but_wrong': 26, 'date_ambiguous': 9, 'date_unchecked': 33, 'failed_read': 6, 'name_damaged': 17, 'name_unchecked': 15, 'type_other': 7, 'type_swap_same_item': 8}

## Gate: PASS

Precision and recall of 'missing' at least 0.95 and zero false completes, on the configurations where people review (the default policy).

- PASS: reviewed_labelled: missing precision >= 0.95
- PASS: reviewed_labelled: missing recall >= 0.95
- PASS: reviewed_labelled: zero false completes
- PASS: reviewed_labelled: every unanswered question stays unclear
- PASS: reviewed_noisy: missing precision >= 0.95
- PASS: reviewed_noisy: missing recall >= 0.95
- PASS: reviewed_noisy: zero false completes
- PASS: reviewed_noisy: every unanswered question stays unclear

## Every configuration

| configuration | items | missing precision | missing recall | false completes | unanswered not unclear | unclear rate | present that are complete |
|---|---|---|---|---|---|---|---|
| reviewed_labelled (gated) | 249 | 1.0 (72/72) | 1.0 (72/72) | 0 | 0 | 0.1818 | 0.6338 |
| reviewed_noisy (gated) | 249 | 1.0 (72/72) | 1.0 (72/72) | 0 | 0 | 0.1818 | 0.6338 |
| before_review_noisy | 249 | 1.0 (45/45) | 0.625 (45/72) | 0 | 0 | 0.6853 | 0.0 |
| auto_labelled | 249 | 1.0 (54/54) | 0.75 (54/72) | 0 | 0 | 0.4825 | 0.2817 |
| auto_noisy | 249 | 1.0 (45/45) | 0.625 (45/72) | 0 | 0 | 0.5944 | 0.1831 |

Unclear is never complete: it sends the item to a person instead of chasing the client. A high unclear rate is review work, not an error; a false complete is the error that matters.

### reviewed_labelled

| expected \ engine | complete | missing | unclear | not_applicable | waived |
|---|---|---|---|---|---|
| present | 45 | 0 | 26 | 0 | 0 |
| missing | 0 | 72 | 0 | 0 | 0 |
| not_applicable | 0 | 0 | 0 | 78 | 0 |
| unknown | 0 | 0 | 28 | 0 | 0 |

### reviewed_noisy

| expected \ engine | complete | missing | unclear | not_applicable | waived |
|---|---|---|---|---|---|
| present | 45 | 0 | 26 | 0 | 0 |
| missing | 0 | 72 | 0 | 0 | 0 |
| not_applicable | 0 | 0 | 0 | 78 | 0 |
| unknown | 0 | 0 | 28 | 0 | 0 |

### before_review_noisy

| expected \ engine | complete | missing | unclear | not_applicable | waived |
|---|---|---|---|---|---|
| present | 0 | 0 | 71 | 0 | 0 |
| missing | 0 | 45 | 27 | 0 | 0 |
| not_applicable | 0 | 0 | 0 | 78 | 0 |
| unknown | 0 | 0 | 28 | 0 | 0 |

Missing-decision disagreements (first 15):
- job003 bank_statements@main_current_account: expected missing, engine unclear ['statements_awaiting_review']
- job004 purchase_invoices: expected missing, engine unclear ['documents_awaiting_review']
- job007 bank_statements@savings_account: expected missing, engine unclear ['statements_awaiting_review', 'documents_could_not_be_read']
- job008 bank_statements@main_current_account: expected missing, engine unclear ['statements_awaiting_review']
- job008 bank_statements@savings_account: expected missing, engine unclear ['statements_awaiting_review']
- job010 purchase_invoices: expected missing, engine unclear ['documents_could_not_be_read']
- job012 bank_statements@main_current_account: expected missing, engine unclear ['documents_could_not_be_read', 'none_received']
- job012 sales_invoices: expected missing, engine unclear ['documents_could_not_be_read']
- job013 bank_statements: expected missing, engine unclear ['documents_could_not_be_read', 'only_outside_period']
- job015 bank_statements@main_current_account: expected missing, engine unclear ['statements_awaiting_review']
- job015 purchase_invoices: expected missing, engine unclear ['documents_awaiting_review']
- job019 purchase_invoices: expected missing, engine unclear ['documents_awaiting_review']
- job020 purchase_invoices: expected missing, engine unclear ['documents_awaiting_review']
- job023 bank_statements@main_current_account: expected missing, engine unclear ['statements_awaiting_review', 'documents_could_not_be_read']
- job023 bank_statements@savings_account: expected missing, engine unclear ['statements_awaiting_review', 'documents_could_not_be_read']

### auto_labelled

| expected \ engine | complete | missing | unclear | not_applicable | waived |
|---|---|---|---|---|---|
| present | 20 | 0 | 51 | 0 | 0 |
| missing | 0 | 54 | 18 | 0 | 0 |
| not_applicable | 0 | 0 | 0 | 78 | 0 |
| unknown | 0 | 0 | 28 | 0 | 0 |

Missing-decision disagreements (first 15):
- job004 purchase_invoices: expected missing, engine unclear ['documents_awaiting_review']
- job007 bank_statements@savings_account: expected missing, engine unclear ['statements_awaiting_review']
- job008 bank_statements@main_current_account: expected missing, engine unclear ['statements_awaiting_review']
- job008 bank_statements@savings_account: expected missing, engine unclear ['statements_awaiting_review']
- job015 bank_statements@main_current_account: expected missing, engine unclear ['statements_awaiting_review']
- job015 purchase_invoices: expected missing, engine unclear ['documents_awaiting_review']
- job019 purchase_invoices: expected missing, engine unclear ['documents_awaiting_review']
- job020 purchase_invoices: expected missing, engine unclear ['documents_awaiting_review']
- job023 bank_statements@main_current_account: expected missing, engine unclear ['statements_awaiting_review']
- job023 bank_statements@savings_account: expected missing, engine unclear ['statements_awaiting_review']
- job024 bank_statements@savings_account: expected missing, engine unclear ['statements_awaiting_review']
- job024 purchase_invoices: expected missing, engine unclear ['documents_awaiting_review']
- job027 bank_statements@main_current_account: expected missing, engine unclear ['statements_awaiting_review']
- job028 bank_statements@main_current_account: expected missing, engine unclear ['statements_awaiting_review']
- job033 purchase_invoices: expected missing, engine unclear ['documents_awaiting_review']

### auto_noisy

| expected \ engine | complete | missing | unclear | not_applicable | waived |
|---|---|---|---|---|---|
| present | 13 | 0 | 58 | 0 | 0 |
| missing | 0 | 45 | 27 | 0 | 0 |
| not_applicable | 0 | 0 | 0 | 78 | 0 |
| unknown | 0 | 0 | 28 | 0 | 0 |

Missing-decision disagreements (first 15):
- job003 bank_statements@main_current_account: expected missing, engine unclear ['statements_awaiting_review']
- job004 purchase_invoices: expected missing, engine unclear ['documents_awaiting_review']
- job007 bank_statements@savings_account: expected missing, engine unclear ['statements_awaiting_review', 'documents_could_not_be_read']
- job008 bank_statements@main_current_account: expected missing, engine unclear ['statements_awaiting_review']
- job008 bank_statements@savings_account: expected missing, engine unclear ['statements_awaiting_review']
- job010 purchase_invoices: expected missing, engine unclear ['documents_could_not_be_read']
- job012 bank_statements@main_current_account: expected missing, engine unclear ['documents_could_not_be_read', 'none_received']
- job012 sales_invoices: expected missing, engine unclear ['documents_could_not_be_read']
- job013 bank_statements: expected missing, engine unclear ['documents_could_not_be_read', 'only_outside_period']
- job015 bank_statements@main_current_account: expected missing, engine unclear ['statements_awaiting_review']
- job015 purchase_invoices: expected missing, engine unclear ['documents_awaiting_review']
- job019 purchase_invoices: expected missing, engine unclear ['documents_awaiting_review']
- job020 purchase_invoices: expected missing, engine unclear ['documents_awaiting_review']
- job023 bank_statements@main_current_account: expected missing, engine unclear ['statements_awaiting_review', 'documents_could_not_be_read']
- job023 bank_statements@savings_account: expected missing, engine unclear ['statements_awaiting_review', 'documents_could_not_be_read']

## Limits

- Synthetic jobs from one generator; labels by construction. A real practice's documents and a real reviewer's mistakes are not modelled.
- The reviewed configurations assume a reviewer who decides every document correctly: they test the engine's logic given correct human decisions, not the reviewer.
- The noisy configurations use error rates chosen for this test, not measured on real documents.
