# Checklist evaluation: heldout_v1

> Synthetic VAT-quarter jobs; labels written by the generator, not reviewed by a person (R23). Engine only: no model, no database.

- Run `heldout_v1__417987b762b6` at 2026-10-12T19:12:49+00:00; engine m5.1 (code sha256 `417987b762b6240d`), template `vat_quarterly` (`3a45c22bf430a509`)
- Dataset `heldout_v1` sha256 `b6a87d359ad2ea07`, 120 jobs; final (held-out) run: True
- Injected extraction errors (noisy configurations): {'checked_but_wrong': 61, 'date_ambiguous': 34, 'date_unchecked': 114, 'failed_read': 27, 'name_damaged': 54, 'name_unchecked': 48, 'type_other': 22, 'type_swap_same_item': 9}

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
| reviewed_labelled (gated) | 758 | 1.0 (201/201) | 1.0 (201/201) | 0 | 0 | 0.2317 | 0.5702 |
| reviewed_noisy (gated) | 758 | 1.0 (201/201) | 1.0 (201/201) | 0 | 0 | 0.2317 | 0.5702 |
| before_review_noisy | 758 | 0.9587 (116/121) | 0.5771 (116/201) | 0 | 0 | 0.7225 | 0.0 |
| auto_labelled | 758 | 1.0 (149/149) | 0.7413 (149/201) | 0 | 0 | 0.5183 | 0.2596 |
| auto_noisy | 758 | 0.9587 (116/121) | 0.5771 (116/201) | 0 | 0 | 0.6261 | 0.1787 |

Unclear is never complete: it sends the item to a person instead of chasing the client. A high unclear rate is review work, not an error; a false complete is the error that matters.

### reviewed_labelled

| expected \ engine | complete | missing | unclear | not_applicable | waived |
|---|---|---|---|---|---|
| present | 134 | 0 | 101 | 0 | 0 |
| missing | 0 | 201 | 0 | 0 | 0 |
| not_applicable | 0 | 0 | 0 | 246 | 0 |
| unknown | 0 | 0 | 76 | 0 | 0 |

### reviewed_noisy

| expected \ engine | complete | missing | unclear | not_applicable | waived |
|---|---|---|---|---|---|
| present | 134 | 0 | 101 | 0 | 0 |
| missing | 0 | 201 | 0 | 0 | 0 |
| not_applicable | 0 | 0 | 0 | 246 | 0 |
| unknown | 0 | 0 | 76 | 0 | 0 |

### before_review_noisy

| expected \ engine | complete | missing | unclear | not_applicable | waived |
|---|---|---|---|---|---|
| present | 0 | 5 | 230 | 0 | 0 |
| missing | 0 | 116 | 85 | 0 | 0 |
| not_applicable | 0 | 0 | 0 | 246 | 0 |
| unknown | 0 | 0 | 76 | 0 | 0 |

Missing-decision disagreements (first 15):
- job003 purchase_invoices: expected missing, engine unclear ['documents_could_not_be_read']
- job005 bank_statements@savings_account: expected missing, engine unclear ['statements_awaiting_review']
- job006 bank_statements@main_current_account: expected missing, engine unclear ['statements_awaiting_review', 'documents_could_not_be_read']
- job006 purchase_invoices: expected missing, engine unclear ['documents_could_not_be_read']
- job011 bank_statements@savings_account: expected missing, engine unclear ['statements_awaiting_review']
- job014 bank_statements@main_current_account: expected missing, engine unclear ['statements_awaiting_review']
- job014 purchase_invoices: expected missing, engine unclear ['documents_awaiting_review']
- job015 sales_invoices: expected missing, engine unclear ['documents_could_not_be_read']
- job016 bank_statements@main_current_account: expected missing, engine unclear ['statements_awaiting_review']
- job016 bank_statements@savings_account: expected missing, engine unclear ['statements_awaiting_review']
- job017 bank_statements@main_current_account: expected missing, engine unclear ['statements_awaiting_review']
- job018 bank_statements@main_current_account: expected missing, engine unclear ['statements_awaiting_review']
- job023 bank_statements@main_current_account: expected missing, engine unclear ['statements_awaiting_review', 'documents_could_not_be_read']
- job023 bank_statements@savings_account: expected missing, engine unclear ['statements_awaiting_review', 'documents_could_not_be_read']
- job025 bank_statements@main_current_account: expected present, engine missing ['statements_awaiting_review', 'partial_coverage']

### auto_labelled

| expected \ engine | complete | missing | unclear | not_applicable | waived |
|---|---|---|---|---|---|
| present | 61 | 0 | 174 | 0 | 0 |
| missing | 0 | 149 | 52 | 0 | 0 |
| not_applicable | 0 | 0 | 0 | 246 | 0 |
| unknown | 0 | 0 | 76 | 0 | 0 |

Missing-decision disagreements (first 15):
- job005 bank_statements@savings_account: expected missing, engine unclear ['statements_awaiting_review']
- job011 bank_statements@savings_account: expected missing, engine unclear ['statements_awaiting_review']
- job014 bank_statements@main_current_account: expected missing, engine unclear ['statements_awaiting_review']
- job016 bank_statements@main_current_account: expected missing, engine unclear ['statements_awaiting_review']
- job016 bank_statements@savings_account: expected missing, engine unclear ['statements_awaiting_review']
- job017 bank_statements@main_current_account: expected missing, engine unclear ['statements_awaiting_review']
- job018 bank_statements@main_current_account: expected missing, engine unclear ['statements_awaiting_review']
- job028 bank_statements@main_current_account: expected missing, engine unclear ['statements_awaiting_review']
- job029 bank_statements@main_current_account: expected missing, engine unclear ['statements_awaiting_review']
- job034 bank_statements@main_current_account: expected missing, engine unclear ['statements_awaiting_review']
- job035 purchase_invoices: expected missing, engine unclear ['documents_awaiting_review']
- job038 bank_statements@main_current_account: expected missing, engine unclear ['statements_awaiting_review']
- job039 purchase_invoices: expected missing, engine unclear ['documents_awaiting_review']
- job040 purchase_invoices: expected missing, engine unclear ['documents_awaiting_review']
- job042 purchase_invoices: expected missing, engine unclear ['documents_awaiting_review']

### auto_noisy

| expected \ engine | complete | missing | unclear | not_applicable | waived |
|---|---|---|---|---|---|
| present | 42 | 5 | 188 | 0 | 0 |
| missing | 0 | 116 | 85 | 0 | 0 |
| not_applicable | 0 | 0 | 0 | 246 | 0 |
| unknown | 0 | 0 | 76 | 0 | 0 |

Missing-decision disagreements (first 15):
- job003 purchase_invoices: expected missing, engine unclear ['documents_could_not_be_read']
- job005 bank_statements@savings_account: expected missing, engine unclear ['statements_awaiting_review']
- job006 bank_statements@main_current_account: expected missing, engine unclear ['statements_awaiting_review', 'documents_could_not_be_read']
- job006 purchase_invoices: expected missing, engine unclear ['documents_could_not_be_read']
- job011 bank_statements@savings_account: expected missing, engine unclear ['statements_awaiting_review']
- job014 bank_statements@main_current_account: expected missing, engine unclear ['statements_awaiting_review']
- job014 purchase_invoices: expected missing, engine unclear ['awaiting_set_confirmation']
- job015 sales_invoices: expected missing, engine unclear ['documents_could_not_be_read']
- job016 bank_statements@main_current_account: expected missing, engine unclear ['statements_awaiting_review']
- job016 bank_statements@savings_account: expected missing, engine unclear ['statements_awaiting_review']
- job017 bank_statements@main_current_account: expected missing, engine unclear ['statements_awaiting_review']
- job018 bank_statements@main_current_account: expected missing, engine unclear ['statements_awaiting_review']
- job023 bank_statements@main_current_account: expected missing, engine unclear ['statements_awaiting_review', 'documents_could_not_be_read']
- job023 bank_statements@savings_account: expected missing, engine unclear ['statements_awaiting_review', 'documents_could_not_be_read']
- job025 bank_statements@main_current_account: expected present, engine missing ['partial_coverage']

## Limits

- Synthetic jobs from one generator; labels by construction. A real practice's documents and a real reviewer's mistakes are not modelled.
- The reviewed configurations assume a reviewer who decides every document correctly: they test the engine's logic given correct human decisions, not the reviewer.
- The noisy configurations use error rates chosen for this test, not measured on real documents.
