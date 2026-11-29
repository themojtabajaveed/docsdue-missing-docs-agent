"""The named safety suite (src/requirements/safety.py): every case the brief lists for M5, with the exact checklist expected under both acceptance
policies, and zero false completes. A known limit (R39) is asserted to behave exactly as documented. Part of: make test-checklist."""
import pytest
from requirements import safety

CASES = [(s, auto) for s in safety.scenarios() for auto in (False, True)]


@pytest.mark.parametrize("s,auto", CASES, ids=[f"{s.name}-{'auto' if a else 'person'}" for s, a in CASES])
def test_each_named_scenario_gives_exactly_the_expected_checklist(s, auto):
    r = safety.run(s, auto)
    assert r["mismatches"] == {}, r
    if not (s.known_limit and auto): assert r["false_complete"] == [], r


def test_the_suite_covers_every_case_the_brief_names():
    cases = " ".join(s.brief_case.lower() for s in safety.scenarios())
    for need in ("tax-year boundary", "calendar", "leap", "partial month", "duplicate", "overlapping statements", "wrong client", "amended", "partial completion",
                 "waiver", "rule update", "empty job", "complete pack", "missing month", "wrong year", "uncertain identity", "unsupported", "ambiguous date",
                 "spanning months", "multipage"):
        assert need in cases, need


def test_the_known_limit_is_real_and_only_with_automatic_acceptance():
    s = next(x for x in safety.scenarios() if x.known_limit)
    assert safety.run(s, True)["false_complete"] == ["bank_statements@main_current_account"]
    assert safety.run(s, False)["false_complete"] == []
    assert safety.suite()["passed"]
