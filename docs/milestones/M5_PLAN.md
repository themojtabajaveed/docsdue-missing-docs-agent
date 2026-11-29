# M5 plan: configurable checklist and precise missing-item decisions

Status: **plan, written before any M5 code.** Written 12 Oct 2026, from `docs/MASTER_BUILD_BRIEF.txt` section 7 (M5), sections 4 and 5 (MVP scope, invariants), and the repository at `3c505b1`.

## What the brief asks for

- **Build:** versioned templates, explicit job periods, item coverage and applicability, a practitioner review workflow, source and evidence explanations, and reasoned overrides. Requirements stay distinct from tax advice.
- **Tests:** `make test-checklist`, `make test-checklist-properties`, `make verify-m5`. Cover the UK tax-year boundary (6 April / 5 April), calendar and company periods, leap dates, partial months, duplicate pages, overlapping statements, mixed clients, amended documents, partial completion, manual waivers and rule updates. Compare against labelled expected checklists.
- **Acceptance:** the proposed precision and recall gate is met on a held-out supported workflow; zero false-complete cases in named safety tests; unknown data stays unclear; a duplicate or out-of-period document cannot make a missing item complete; a rule change invalidates cached results safely.
- **Invariants it must honour (brief section 5):**
  1. Receipt is not validation, and validation is not accounting approval.
  2. Only a person or a reviewed deterministic policy accepts a document.
  6. "Not applicable" needs an actor and a reason.
  7. A rule change creates a new version, and old decisions stay tied to the version they used.
- **Scope note (brief section 4):** do not infer the whole invoice set from what arrived, and show that limit. A missing VAT number is an informational flag, not a tax conclusion.

## Where the repository stands

- **Old engine:** `src/checklist/engine.py` is 46 lines. An item is "complete" as soon as any document of the right type exists. It never checks the period, the client, or whether a person accepted the document.
- **Open risks that are M5's:**
  - **R1:** out-of-period documents complete items.
  - **R2:** five rule document types (`asset_invoice`, `directors_loan_record`, `debtors_creditors_list`, `vat_return`, `takings_record`) are outside the extractor's vocabulary, so those items can never complete.
  - **R4:** every unclear item is worded as a VAT problem.
  - **R10:** the rules say VAT "cannot be reclaimed", and `not_proforma` is declared but never enforced.
  - **R11:** coverage is by month labels, with no 6 April boundary, no partial months, and no handling of overlapping or amended statements.
- **What M0–M4 already give us:**
  - `mda.jobs` has explicit `period_start` and `period_end`.
  - Uploads carry a content hash, and duplicates are detected within a practice.
  - Extraction (M4) gives a document type and per-field values checked against the document's own text with page and quote, keeps both readings of an ambiguous date, and records an immutable review history.
- **Gaps that shape this plan:**
  - Extraction does not capture a sales invoice's **issuer** (for a sales invoice, the client is the issuer).
  - Extraction does not capture a **bank account number**.
  - Changing the prompt would void the approved run, so M5 does not change it.

## Build order

Six steps. Each ends with passing tests and evidence in `artifacts/milestones/M5/`.

1. **Template format and loader** (new `src/requirements/`, plain Python, no model).
   - A strict YAML format: unknown keys refused, stable item IDs, a cited source for every item, neutral non-advisory wording.
   - A version is identified by the hash of its content.
   - Automatic matching may only use document types the extractor can return.
   - The three rule files move to the new format.
   - The old engine stays frozen, serving only the old pipeline and dashboard regressions.
2. **Period and coverage logic** (plain Python).
   - **Period shape checks:**
     - A tax year must run exactly 6 April to 5 April.
     - A VAT quarter is three whole months; any other length needs a stated reason.
     - A company period runs from 1 day to 18 months, with the source cited.
   - **Coverage** is worked out to the day, as the union of statement periods. Gaps are reported as date ranges.
   - **Dates on the boundary:** a date inside the period counts, inclusive at both ends. An ambiguous date whose two readings fall on different sides of the boundary is **unclear**.
3. **Decision logic** (plain Python).
   - **Inputs:** template version, job period, job facts, documents with their extraction and review state, and practitioner decisions.
   - **Output per item:**
     - a state with reason codes;
     - the linked evidence (document, page, quote);
     - any gaps;
     - a plain-English explanation whose unclear-item wording is specific to the rule (R4 at the data level).
4. **Migration 0008.**
   - **Tables:**
     - template versions, immutable once published;
     - each job's checklist, pinned to one template version;
     - per-job requirement items, including manual ones;
     - job facts;
     - evidence links (accept or reject, with who and why);
     - practitioner decisions, as append-only history that requires a reason;
     - immutable checklist snapshots, recording their version and an inputs hash.
   - **Staleness:** a trigger bumps a "needs recompute" counter whenever any input changes.
   - **Security:** forced row-level security, and new functions owned by a narrow `mda_checklist` role, matching M2–M4.
5. **Staff API.**
   - **Routes:**
     - `GET /jobs/{id}/requirements` (from the brief), which recomputes if the snapshot is stale;
     - decisions: not applicable, waive, confirm the set is complete, reopen;
     - evidence accept and reject;
     - manual items, job facts, and template assignment or upgrade;
     - admin-only template clone, edit and publish.
   - **Behaviour:** a version check on every write, and the same error format as M2–M4.
6. **Checklist eval, evidence and docs.**
   - **Data:**
     - synthetic job scenarios: a development set of about 40 jobs and a held-out set of about 120, with labelled expected checklists;
     - a named safety suite with one scenario per case in the brief's list.
   - **Scoring:** the full evidence routine, plus ADR-011, the risk register and STATUS (see the next section). Then a PR, stopping at ready-to-merge.

## Test and evidence pattern

Same as M4: real tests behind each `make` target, machine-readable results, and nothing that only prints PASS.

| Target | What it runs |
|---|---|
| `make test-checklist` | Unit tests for the template loader, periods, coverage and decisions; database tests against a disposable PostgreSQL 16 (cross-tenant access, runtime roles, immutability, version conflicts, append-only history); API tests. |
| `make test-checklist-properties` | Hypothesis property tests: adding a duplicate, out-of-period, wrong-client or unaccepted document never completes an item; coverage doesn't depend on order or overlap; leap days; 5/6 April and quarter boundaries; a rule change always marks snapshots stale. |
| Checklist eval | Labelled expected checklists, dev and held-out (held-out run once). The confusion table for missing/unclear/complete, precision and recall on "missing", the false-complete count, the unclear rate, and per-scenario results for the safety suite. |
| `make verify-m5` | All of the above with test-count floors, plus a step-by-step lifecycle transcript and a mutation negative check (deliberately break each safety rule and confirm a test fails). M0–M4 verify must still pass as a regression check, and so must a fresh-clone verify. |

The documentation updates in step 6 are:
- **ADR-011:** the design decision record.
- **Risk register:** close or narrow R1, R2, R4, R10 and R11.
- **STATUS and `docs/milestones/M5.md`:** a five-line founder summary.

The whole milestone makes no model calls, needs no key and costs nothing.

## Not built in M5

- **Out of scope:**
  - **The staff screen** (M6): M5 is API and data only.
  - **Drafts, chase wording, approvals or sending** (M6, M7). The rule-specific explanations are data that M6 drafts will use.
  - **Reminders** (M8).
  - **Prompt or vocabulary changes.** No issuer or account-number field, and no new document types: that would void the approved v3 run and needs its own eval (a later v4).
- **Kept narrow on purpose:**
  - **No fuzzy name matching,** no Companies House lookups, no bank-to-invoice matching.
  - **No inferring a full invoice set** from what arrived.
  - **No support claim for Self Assessment or limited-company year-end** beyond their regression fixtures.
- **Needs other people or milestones:**
  - **No practitioner sign-off** on templates (none exists yet, R17).
  - **No independent double labelling** (R23; it needs people).
  - **No end-to-end live-model checklist run** as an M5 gate (decision 11).

## Decisions, with recommendations

| # | Decision | Recommendation |
|---|---|---|
| 1 | Which workflows are supported | VAT quarterly is the supported workflow, because it is the pilot wedge. Self Assessment and limited-company year-end move to the new format but are labelled "not supported for pilot". Every template shows "not practitioner-reviewed" until a practitioner reviews it. |
| 2 | Who accepts a document as evidence | A person, by default. Also build an automatic-acceptance policy, off by default, that an admin can switch on, with every switch audited. It would accept a document only if all of these hold: the right type, every needed value checked against the document, a confirmed client, and a date or coverage inside the period. Both modes are measured, and the safety suite runs against both. |
| 3 | "All sales / purchase invoices" items | These never complete from a document count. The checklist shows how many arrived and how many fall in the period, and stays unclear until a practitioner records "set confirmed complete". The brief itself says the full invoice set can't be inferred from what arrived. |
| 4 | Bank statement coverage | Worked out to the day, per account. Each account is a configured item. With more than one account, a reviewer assigns each statement, because account numbers aren't extracted. A statement with no stated period is unclear. |
| 5 | Matching a document to the client | Exact match after tidying the text (case, punctuation, "Ltd" vs "Limited") against the client name plus admin-entered aliases. No fuzzy matching. OCR damage such as "5YN" goes to review. A sales invoice's issuer is confirmed by a reviewer. No prompt change in M5. |
| 6 | R2's five out-of-vocabulary document types | These become reviewer-assigned items: a reviewer links any document to them, and they are never matched automatically. The extractor vocabulary and prompt stay unchanged. |
| 7 | A condition nobody has answered (e.g. "issued credit notes?") | Unclear, with the question shown to staff. Today such an item is silently skipped. |
| 8 | Item states | `complete`, `missing`, `unclear` (with a reason code), `not_applicable`, `waived`. Not-applicable and waived need an admin or reviewer plus a reason. Any decision can be reopened. History is append-only. |
| 9 | Rule updates | Each job stays pinned to its template version. Moving a job to a new version is an explicit action and creates a new snapshot. Earlier decisions carry over only for items whose definition is identical; the rest are dropped with a visible notice. |
| 10 | Who can configure templates | Built-in YAML templates reviewed in code, plus practice copies that an admin clones, edits and publishes as immutable versions, plus manual items per job. |
| 11 | The eval gate | The brief's gate: at least 95% precision and recall on "missing", and 0 false-completes, on the held-out set. The checklist is fed (a) labelled extraction and (b) extraction with M4-style errors injected. Tuning uses the development set only, and the held-out set is run once. Labels come from the synthetic generator, so the R23 caveat stays. An end-to-end run with the live model is optional, the founder's call, and not an M5 gate. |
| 12 | VAT wording (R10) | Delete the "cannot be reclaimed" wording. A missing VAT number becomes an informational flag that never changes an item's state. Delete the `not_proforma` check, because pro-forma detection isn't extracted. |
| 13 | Getting the eval records onto `main` | The live run, the approval record and the dev_v1 relabel exist only on a working branch (up to `3c505b1`). Bring them onto `main` in a small separate change first, then build M5 on a fresh branch from the updated `main`. |

Separate open item, not part of M5: whether to apply the same counterparty correction to heldout_v1's junk documents (see `docs/EVAL_LABELLING.md`).
