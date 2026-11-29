# Evaluation labelling guide

Applies to every manifest in `data/eval/manifests/` (regression_v1, dev_v1, heldout_v1). All documents are synthetic. Never add a real client document to any of them, and never show reviewers anything outside `data/eval/` and `data/evalset/`.

## Where labels stand today (read this first)

| Fact | State |
|---|---|
| Who wrote the labels | `scripts/generate_eval_sets.py` and `scripts/generate_evalset.py`: the labels are the values the generator put into each file ("by construction"). |
| Independently reviewed by a person | **No independent double review yet.** Every `review.status` is `generator_by_construction`, `legacy_by_construction`, `needs_visual_check` or `needs_double_review`, except three labels a reviewer corrected on 12 Oct (two in dev_v1, one in heldout_v1; `reviewer_corrected`, below). None is `double_reviewed`. |
| Who reviews | Founder reviews the queues; a sample is spot-checked by a second person (founder decision, 12 Oct). Not started. |
| Review queues | `data/eval/review/*_review_queue.csv` list every document a generator cannot vouch for: ambiguous dates (dd/mm vs mm/dd) and every photo or scanned page (legibility after blur and rotation was never checked by a person). All rows say `unreviewed`. |
| Consequence | The brief's release gate "independently labelled held-out set" is **not met**. Scores on these sets are engineering signals on synthetic text, not accuracy claims. |

## What each label means

| Field | Rule |
|---|---|
| `doc_type` | One of the extractor vocabulary in `src/extract/prompt.py`. Menus, personal messages, bookings and other non-business items are `other`. |
| `date` | The document's own date as `YYYY-MM-DD`. Numeric dates are read **UK day/month/year**. `null` when no date is printed or the field is blank/illegible. Do not infer a date from other content. |
| `total` | The number on the total line (`Total GBP`, `Amount due`, `Grand total`), in pounds, no currency symbol. `null` when no total is printed. **Do not add up line items to invent a total.** |
| `counterparty` | The other party: the supplier on purchase documents, the customer on sales invoices. Written the way the generator intended (`Name (SYN)`). |
| `counterparty_printed` | Only where the file prints the name differently (OCR-style damage such as `5YN` or `Denta1`). It is the secondary "as printed" truth. The primary truth stays the intended name. |
| `addressed_to` | The "Billed to" party. `null` for non-business items. |
| `issue` | `none`; `wrong_year` (date outside the manifest period); `wrong_client` (billed to someone other than the manifest client); `not_a_business_doc`. Exactly one value, first match wins in this order: not a business doc, wrong client, wrong year (same order as `src/validate.py`). |
| `vat_number_present` | `true` only if a VAT number is printed. |

A null label is a claim: "the file does not show this". A model that answers with a value for a null label has **hallucinated**, and the report counts it separately from a wrong value.

## Double-review protocol (to be run by people; not yet run)

1. Two reviewers each open only the file (never the manifest label, never the generator) and write their label for every queued row in `reviewer1_label` and `reviewer2_label` (JSON of the fields above).
2. Rows where both agree on every field become `agreed_label`, status `double_reviewed`.
3. Rows where they differ go to a third decision-maker (the founder or a practising accountant), who writes `agreed_label` and a one-line reason. Record the number of disagreements per field and report agreement alongside any score.
4. A reviewer who finds the file itself ambiguous marks the field `ambiguous`; the document stays in the set with `flags.ambiguous_fields`. **Founder rule (12 Oct 2026):** such a document is "unclear" (the same tri-state as the product) and must never be auto-completed. The scorer enforces it without changing any label: auto-accepting a flagged document counts as a silent error even if the model's reading matches the reference label; routing it to a person is the correct outcome.
5. Changing any label is a **new manifest version** of the same split (its `manifest_version` goes up and the old manifest is archived; see "Reviewed label corrections" below), a new hash in `data/eval/manifests/FROZEN.json` and a note in the milestone doc. Editing a frozen manifest in place is detected by `make eval-regression-offline` and `python -m evalkit check`.
6. Reviewers sign off in the PR description with their role (not their client names). Reviewer notes must not contain client identifiers.

## Reviewed label corrections

A label the generator wrote can be ruled wrong by a reviewer. That is a product decision about what the label means, never a way to lift a score, and it is recorded
four times over:

1. `LABEL_CORRECTIONS` in `scripts/generate_eval_sets.py`: the decision, who made it, why, and the run that raised it. Regenerating reproduces it; the files never change.
2. The manifest: `manifest_version` goes up, a `label_changes` entry lists each old and new value, and each document gets `review.status = reviewer_corrected`
   with the previous value. `FROZEN.json` is updated in the same commit.
3. The previous manifest is archived byte for byte in `data/eval/manifests/history/<name>@<first 16 hex of its content hash>.json`. `evalkit rescore` scores a
   run against the manifest it was made on (the archive, when the current one differs), so every earlier run still rescores IDENTICALLY. A run whose
   manifest is neither current nor archived is refused, never scored against other labels.
4. The run that raised it gets an addendum scoring the same raw replies against the corrected labels, leaving its own report untouched.

| Date | Split | Documents | Change | Decided by |
|---|---|---|---|---|
| 12 Oct 2026 | dev_v1 (v1 to v2) | `dev-111` (pizza menu), `dev-113` (cinema tickets) | `counterparty` null to `Luigi's Corner`, `Odeon Riverside`. Counterparty is the other business named; these documents name one. They stay `other` / `not_a_business_doc`. The trailing "(SYN)" on junk lines tags the document, not the business, so it is not part of the name. | Label correction recorded after run `dev_v1__v3__gemini-gemini-3.5-flash-lite__20261012T130040Z` (addendum `evals/m4/runs/dev_v1__v3__gemini-gemini-3.5-flash-lite__20261012T130040Z/LABEL_CORRECTION.md`) |
| 12 Oct 2026 | heldout_v1 (v1 to v2) | `heldout-219` (kebab shop flyer) | `counterparty` null to `Anatolia Grill`, the same rule as dev_v1. Of the ten held-out junk documents it is the only one that names a business: `heldout-221` ("Holiday rental confirmation - Cornwall cottage") names a property, so it stays null. Made before any model has seen the held-out set. | Label correction, same rule as dev_v1 |

## Known limits of the sets

- One generator per split, shared templates across splits: a model that memorises the template looks better here than on real documents.
- Photo and scan degradation is mild (blur, small rotation, speckle). Real phone photos are worse.
- UK-style names and amounts only; no credit notes, no multi-currency, no handwritten text.
- 20 held-out and 10 dev files are deliberately unsupported (empty, truncated, zip, encrypted PDF, 21-page PDF, random binary); they test refusal, not extraction.
