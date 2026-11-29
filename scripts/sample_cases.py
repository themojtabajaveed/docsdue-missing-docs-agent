"""The hands-on sample demo's cases (docsdue/sample-only-hands-on), read from the manifest the hosting agent supplied
(docs/sample_demo/docsdue-fixture-test-manifest.csv, status PROPOSED ONLY). Each case is built from the one fixture its row names and from
nothing else:

  - a row naming a safety scenario (src/requirements/safety.py) takes that scenario's documents, links, decisions, facts, period and template;
  - a row naming a checklist unit test takes that test's own fixture (tests/checklist_support.py builders, the test's arguments).

The only change made to a fixture is the client's name: the manifest gives each case its synthetic client, so the fixture's client name
(and only that exact name) is replaced by it, on the job and wherever a document is addressed to the client. Every other name, date, file name,
reason and state is the fixture's own. A row that cannot be built without adding something its fixture does not have is not built: it is listed
in NOT_BUILT with the reason, so the demo never claims more than it shows. Tax-year and calendar-year cases are excluded (none of the
manifest's rows is one; the two such safety scenarios are not in the manifest, and cases() refuses any template other than the VAT quarter).

The demo runs with the product's default policy: a person accepts evidence (automatic acceptance off). The known-limit row keeps that default
and carries the scenario's own note of what automatic acceptance would do instead."""
import csv, dataclasses, datetime as dt, pathlib, sys
ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "src"), str(ROOT / "tests")]
from requirements import engine as E, safety, template as T              # noqa: E402
from requirements.periods import Range                                     # noqa: E402
import checklist_support as CS                                             # noqa: E402

MANIFEST = ROOT / "docs" / "sample_demo" / "docsdue-fixture-test-manifest.csv"
D = dt.date

# rows that need something their fixture does not have; each stays out of the demo until someone decides what to add
NOT_BUILT = {
    "DD-08": "The uncertain_identity scenario's document is addressed to 'Mar1owe Trading Ltd (5YN)', a damaged form of the fixture's own client "
             "name. Renamed to Dunmere Catering, that is no longer a damaged form of the client's name but a different name, so the case would test "
             "a wrong client (DD-07), not an uncertain one. Building it needs a damaged form of 'Dunmere Catering', which no fixture has.",
    "DD-09": "The duplicate_upload scenario's only document is marked duplicate without naming an original. The database (and the real intake) "
             "requires every duplicate to point to the upload it duplicates, and the scenario has no original upload.",
    "DD-22": "No fixture: the row says no dedicated absent-date test exists. Building it needs a document, its type and its period, none of which a "
             "fixture gives.",
    "DD-24": "Extraction-level fixture only (test_a_reversed_statement_period_is_flagged): one statement's two period fields, with no job, client "
             "period, checklist or account. Building a case needs that job context.",
    "DD-25": "Extraction-level fixture only (the money parser's flags): amounts with no document, job or checklist item. The checklist does not "
             "use amounts, so a case also needs a screen that shows extraction flags.",
    "DD-26": "Extraction-level fixture only (a quote checked against document text): one 'total' field, with no document type, job or checklist "
             "item. Building a case needs that context.",
    "DD-27": "Extraction-level fixture only (a 'total' read from a picture with no text layer): no document type, job or checklist item. Building "
             "a case needs that context.",
}

# row -> the fixture it is built from: ("safety", scenario name) or ("unit", builder)
def _dd21():   # tests/test_checklist_units.py::test_documents_still_being_read_or_unreadable_stop_a_missing_item_being_chased
    return dict(docs=(CS.pending("u3", state="failed_recoverable"),), reason="all_providers_failed:malformed_json")


def _dd23():   # tests/test_checklist_units.py::test_an_unchecked_date_is_never_accepted_automatically (its first document)
    return dict(docs=(CS.inv("p1", D(2026, 2, 3), status="needs_review"),))


SOURCES = {
    "DD-01": ("safety", "empty_job"), "DD-02": ("safety", "complete_pack"), "DD-03": ("safety", "missing_month"), "DD-04": ("safety", "partial_month"),
    "DD-05": ("safety", "partial_upload"), "DD-06": ("safety", "wrong_year"), "DD-07": ("safety", "wrong_client"), "DD-10": ("safety", "amended_statement"),
    "DD-11": ("safety", "unsupported_file"), "DD-12": ("safety", "ambiguous_date"), "DD-13": ("safety", "overlapping_statements"),
    "DD-14": ("safety", "statement_without_period"), "DD-15": ("safety", "still_processing"), "DD-16": ("safety", "unanswered_question"),
    "DD-17": ("safety", "rule_update"), "DD-18": ("safety", "manual_waiver"), "DD-19": ("safety", "leap_day"), "DD-20": ("safety", "two_accounts"),
    "DD-21": ("unit", _dd21), "DD-23": ("unit", _dd23), "DD-28": ("safety", "checked_but_wrong_value"),
}
# the reason the real intake records for an encrypted PDF (src/intake/formats.py), for the one rejected upload (DD-11, "locked.pdf")
REJECTED_REASON = "encrypted_pdf"


@dataclasses.dataclass
class Case:
    id: str
    row: dict
    client: str
    source: str                       # where the fixture comes from, for the demo's case notes and the tests
    template: T.Template              # the checklist the job ends on
    decided_on: T.Template            # the checklist its decisions were made against (differs only for the rule-update case)
    period: Range
    facts: dict
    docs: tuple
    links: tuple
    decisions: tuple
    known_limit: str | None = None
    failure_reason: str | None = None  # for a document whose reading failed: the reason the real worker records

    @property
    def group(self) -> str: return self.row["group"]

    def job(self, auto: bool = False) -> E.Job:
        return E.Job(self.period, (self.client,), dict(self.facts), self.docs, self.links, self.decisions, auto)

    def expected(self) -> dict:
        """The engine's own checklist for this case under the default policy: what the recorded demo must show."""
        return E.evaluate(self.template, self.job(False))


def rows() -> list[dict]:
    with MANIFEST.open(newline="") as f: return list(csv.DictReader(f))


def _rename(doc: E.Document, old: str, new: str) -> E.Document:
    fields = {k: (dataclasses.replace(v, text=new) if k == "addressed_to" and v.text == old else v) for k, v in (doc.fields or {}).items()}
    return dataclasses.replace(doc, fields=fields)


def cases() -> list[Case]:
    scen = {s.name: s for s in safety.scenarios()}
    out = []
    for r in rows():
        if r["id"] in NOT_BUILT: continue
        kind, src = SOURCES[r["id"]]
        if kind == "safety":
            s = scen[src]
            assert r["existing_scenario_or_reason"] == s.name, (r["id"], s.name)
            old = safety.CLIENT
            c = Case(r["id"], r, r["synthetic_client"], f"src/requirements/safety.py: {s.name}", s.template,
                     safety.VAT if s.name == "rule_update" else s.template, s.period, dict(s.facts),
                     tuple(_rename(d, old, r["synthetic_client"]) for d in s.docs), tuple(s.links), tuple(s.decisions), s.known_limit)
        else:
            f = src()
            c = Case(r["id"], r, r["synthetic_client"], f"tests/test_checklist_units.py: {r['existing_test_function']}", CS.VAT, CS.VAT, CS.Q1, dict(CS.VAT_FACTS),
                     tuple(_rename(d, CS.CLIENT, r["synthetic_client"]) for d in f["docs"]), (), (), None, f.get("reason"))
        if c.template.content["period_kind"] != "vat_quarter" or c.decided_on.content["period_kind"] != "vat_quarter":
            raise ValueError(f"{c.id}: only VAT-quarter cases belong in the sample demo (no tax-year or calendar-year case)")
        out.append(c)
    unknown = {r["id"] for r in rows()} - set(SOURCES) - set(NOT_BUILT)
    if unknown: raise ValueError(f"manifest rows with no source and no reason: {sorted(unknown)}")
    return out


def summary() -> dict:
    rs = rows()
    built = [c.id for c in cases()]
    return {"rows": len(rs), "built": built, "not_built": {k: NOT_BUILT[k] for k in sorted(NOT_BUILT)},
            "groups": {g: [r["id"] for r in rs if r["group"] == g and r["id"] in built] for g in sorted({r["group"] for r in rs})}}


if __name__ == "__main__":
    import json
    print(json.dumps(summary(), indent=1))
    for c in cases(): print(c.id, c.client, {i["key"]: i["state"] for i in c.expected()["items"]})
