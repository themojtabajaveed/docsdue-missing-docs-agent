"""The product's name, in one place: confirmed by the founder on 14 Oct 2026. Every page, title, piece of page metadata, the public demo's
review shell, and every script and test that shows or checks the name read it from here, at render time, so a rename is this one line.

Docs keep the name in prose (Markdown cannot read a constant; docs/milestones/UX_PLAN.md, call C-15), so a rename also needs one
find-and-replace there. tests/test_product_name.py fails if the name is typed anywhere else, and proves a rename reaches every page.
Technical identifiers in lower or upper case (the docsdue schema, the docsdue_app role, DOCSDUE_* settings) are not the display name and
stay put through a rename: renaming a database schema is a migration, not a copy change."""
NAME = "DocsDue"
