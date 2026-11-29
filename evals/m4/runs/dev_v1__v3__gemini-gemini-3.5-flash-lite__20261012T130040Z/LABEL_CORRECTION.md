# Label correction addendum: run dev_v1__v3__gemini-gemini-3.5-flash-lite__20261012T130040Z

On 12 Oct 2026 two dev_v1 labels were ruled wrong, not the model: `dev-111` (a pizza menu) and `dev-113` (cinema tickets) name a business, so
their `counterparty` label should be that name, not null. The documents are still not business records (`doc_type` other, issue `not_a_business_doc`).
The trailing "(SYN)" on these junk lines tags the document, not the business (the same template writes "Birthday card list (SYN) - Mum..."), so the labels
are `Luigi's Corner` and `Odeon Riverside`.

- **What changed:** `data/eval/manifests/dev_v1.json` is now manifest version 2 (content sha256 `d536dfea97925c08`), with a `label_changes` entry and
  `review.status = reviewer_corrected` on both documents. The files themselves did not change. The correction lives in `LABEL_CORRECTIONS` in
  `scripts/generate_eval_sets.py`, so regenerating reproduces it. `FROZEN.json` was updated deliberately.
- **What did not change:** this run's `report.json` and `report.md`, which the model-config approval names by sha256 (`1742ef0a...`). Version 1 is archived
  byte for byte at `data/eval/manifests/history/dev_v1@7a159017f7ddee2c.json`, and `evalkit` rescoring uses it for any run made on it, so this run and
  every earlier dev_v1 run still rescore IDENTICALLY.
- **The same raw replies, scored both ways** (`rescore_dev_v1_manifest_v2.json` has the full metrics):

| labels | counterparty correct | hallucinated | wrong value | all fields correct | review rate | silent errors |
|---|---|---|---|---|---|---|
| v1 (original) | 106/116 = 91.4% | 2 | 8 | 106/116 = 91.4% | 90.5% | 0 |
| v2 (corrected) | 108/116 = 93.1% | 0 | 8 | 108/116 = 93.1% | 90.5% | 0 |

The correction is a reviewed product decision about what the label means, made after seeing this run's output. It was not tuned toward a target: the
model-config gate has no numeric pass mark (M4 decision 4), and the approval was given on the original report. The held-out set has the same pattern on its junk documents (for example "Kebab shop flyer - Anatolia Grill"),
but no decision covers it, so it is unchanged (see docs/EVAL_LABELLING.md).
