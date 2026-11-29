# The hands-on sample demo

Branch `docsdue/sample-only-hands-on`. It is built from `ad40395e86eb4d2808257b71bf211f2fbaf9bf8c` and is not deployed.

This is a public demo on sample data only. It holds 21 made-up cases from the manifest `docsdue-fixture-test-manifest.csv` in this folder. The manifest came from the hosting agent; its status is PROPOSED ONLY, and it is kept here as relayed.

## The agreed rules

| Rule | Where it is enforced | Test |
|---|---|---|
| The banner reads exactly "Interactive demo using sample data. Changes reset. No real documents or emails." | `pages.DEMO_BANNER`; the demo shell | `test_sample_demo.py`, `test_sample_demo_browser.py` |
| The upload button accepts no file and answers exactly "To try it with your own files, contact us." | A plain button, not a file input. A dropped file is never read. Every upload path on the server refuses. | Both files |
| There is no sample picker | The cases are in the review queue | — |
| State lives in the tab's memory, with a Reset control | `S.sandbox` in `app.js`. No storage, no cookie, no server state. A reload or Reset demo starts again. | `test_sample_demo_browser.py` |
| Nothing is sent and no email transport exists | The public app has no mail module. Writes never leave the browser. Buttons that would open a mailbox are off. | Both files |
| Staff APIs stay blocked | Every route in `src/api/app.py` is refused (writes) or answers only recorded sample data (reads) | `test_every_staff_api_route_is_blocked_on_the_public_site` |
| Truthful wording ("common document-checking scenarios"; never "everything", production-ready, or "sends email") | `pages.py`, demo copy | `test_the_copy_names_21_common_scenarios_and_never_claims_more` |
| No tax-year or calendar-year cases | `sample_cases.cases()` refuses any template other than the VAT quarter | `test_every_manifest_row_is_built_from_its_fixture_or_listed_with_its_reason` |
| One product-name constant | `product.NAME`, unchanged | `test_product_name.py` |

## The 21 cases

| Group | Built | Left out |
|---|---|---|
| Core (21 rows) | DD-01 to DD-07, DD-10 to DD-21 (19 cases) | DD-08, DD-09 |
| Extraction (6 rows) | DD-23 (1 case) | DD-22, DD-24, DD-25, DD-26, DD-27 |
| Labelled known limit (1 row) | DD-28 | — |

**How each case is built.** Each case comes from the one fixture its row names: a safety scenario in `src/requirements/safety.py`, or a checklist unit test's own fixture. The only change to the fixture is the client's name, which comes from the manifest. Each client also gets a made-up contact address on the reserved `.example.test` domain. That domain cannot receive mail; the addresses were agreed for the demo only.

**How it is recorded.** `scripts/build_sample_demo.py` (`make sample-demo`) does the following:

1. It puts each case into a throwaway PostgreSQL 16, exactly as the fixture says.
2. It records the real API's answers.
3. It stops if any recorded checklist differs from the engine's own answer for the fixture.

**The visitor's steps.** For each case it also records every step the evidence screen offers for the case's finding, then a chase draft and its approval where the API allows them. Each step is applied through the real API to a fresh copy of the case. A visitor's choice only selects which recorded answer the tab shows; it is never sent. A step that was not recorded says so.

**Fixture decisions the API refuses.** Under the default policy, where a person accepts evidence, the real API refuses four fixtures' "confirm the set is complete" decisions, because nothing has been accepted yet. This affects DD-02, DD-06, DD-07 and DD-12. The refusal is recorded with each case. Without those decisions the engine gives the same states and reasons.

**The known limit.** DD-28 is labelled "Known limit" in the queue row, the preview and the case note, using the safety scenario's own text. The demo runs DD-28 with the default policy, so its statement waits for a person.

## The 7 rows not built, and why

The reasons are in `scripts/sample_cases.py` (`NOT_BUILT`) and are served at `/demo/cases.json`.

- **DD-08:** the damaged name in the scenario is a damaged form of a *different* client's name. With the manifest's client name, the case would become a wrong-client case.
- **DD-09:** the duplicate names no original upload, and the database requires one.
- **DD-22:** there is no fixture.
- **DD-24 to DD-27:** these are extraction-level fixtures only, with no job, period or checklist item.

The founder agreed to launch with the 21 built cases and leave these 7 out for now.

## How the old dataset is still tested

The review screen's features (overdue marks, not-delivered chases, printing, the proof chain of an already-approved draft) are still tested. They run on the M10 dense demo's 20 jobs, which are kept as `tests/fixtures/m10_demo_snapshot`. `make demo-snapshot` now writes there, so it cannot overwrite the live dataset.

## Could not be verified here

- Real phones, real screen readers, and Safari or Firefox.
- How the host's cache treats `/demo/cases.json`.
- Whether the founder's chosen host serves a 3.4 MB recording fast enough on a cold start.
