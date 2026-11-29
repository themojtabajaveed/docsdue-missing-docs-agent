# Milestone records

These files are the engineering records written while each milestone was built (October and November 2026): a plan before the work, and a record after it. They are kept as written, as history. For the current state, read `docs/STATUS.md`.

Two kinds of reference in them do not resolve in this public copy:

- **Paths under the artifacts folder** (for example evidence in a milestone's folder). Those run records were committed in the private build repository and are not carried here. Each milestone's verify target regenerates them locally (for example `make verify-m2` writes the M2 evidence). See "Milestone audit targets" in `README.md`.
- **Internal-only documents**: the build brief (`docs/MASTER_BUILD_BRIEF.txt`), the pilot-discovery notes (`docs/PILOT_DISCOVERY.md`), the legal-notes draft (`docs/milestones/LEGAL_RISK_NOTES.md`), and the review, hand-off, merge-readiness and release-integration notes. They are not in this copy. Where an audit script checked one of them, it now says so and skips that check.
