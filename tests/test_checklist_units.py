"""The checklist without a database: templates, periods, name matching and every scenario the brief names for M5 (tax-year boundary, calendar and
company periods, leap dates, partial months, duplicates, overlapping statements, mixed clients, amended documents, partial completion, waivers and
rule updates). Part of: make test-checklist."""
import copy, datetime as dt
import pytest
from checklist_support import *                                     # noqa: F403 (builders)
from requirements import engine as E, names, periods as P, template as T
from requirements.periods import Range

D = dt.date


# ============================================================================================ templates
def test_every_builtin_template_is_valid_and_cites_gov_uk_for_every_item():
    for k, t in TPL.items():
        assert T.validate(t.content) == [], k
        assert all(t.sources[i["source"]]["url"].startswith("https://www.gov.uk/") for i in t.items)
    assert TPL["vat_quarterly"].content["supported_for_pilot"] is True                           # decision 1
    assert not TPL["sole_trader_sa"].content["supported_for_pilot"] and not TPL["ltd_year_end"].content["supported_for_pilot"]
    assert not any(t.content["practitioner_reviewed"] for t in TPL.values())


def test_r2_types_outside_the_extractors_vocabulary_are_reviewer_assigned_not_unsatisfiable():
    for t in TPL.values():
        for i in t.items:
            if i["kind"] == "reviewer_assigned": assert "doc_types" not in i and i["evidence_hint"]
            else: assert set(i["doc_types"]) <= set(T.MATCHABLE), i["key"]
    old = {"asset_invoice", "directors_loan_record", "debtors_creditors_list", "vat_return", "takings_record"}
    assert not any(set(i.get("doc_types", [])) & old for t in TPL.values() for i in t.items)


def test_r10_no_template_states_a_tax_outcome_and_the_unenforced_proforma_check_is_gone():
    for t in TPL.values():
        c = {**t.content, "sources": [{k: v for k, v in x.items() if k != "url"} for x in t.content["sources"]]}     # a gov.uk address may say anything
        blob = str(c).lower()
        assert "reclaim" not in blob and "not_proforma" not in blob


def bad(change):
    d = copy.deepcopy(VAT.content); change(d); return T.validate(d)


@pytest.mark.parametrize("change,why", [
    (lambda d: d.update(extra=1), "unknown keys"),
    (lambda d: d["items"][0].update(colour="red"), "unknown keys"),
    (lambda d: d["items"][0].update(doc_types=["vat_return"]), "not types the extractor can return"),
    (lambda d: d["items"][0].update(source="nowhere"), "is not declared"),
    (lambda d: d["items"][0].update(label="Invoices (VAT cannot be reclaimed without a number)"), "tax conclusion"),
    (lambda d: d["items"][0].update(request="send {secret}"), "unknown placeholders"),
    (lambda d: d["items"][0].update(kind="coverage"), "coverage"),
    (lambda d: d["items"][3].update(when={"fact": "vat_scheme", "equals": "imaginary"}), "must use its options"),
    (lambda d: d["items"][3].update(when={"fact": "not_asked", "equals": True}), "undeclared fact"),
    (lambda d: d["sources"][0].update(url="https://example.com/x"), "gov.uk"),
    (lambda d: d["items"].append(dict(d["items"][0])), "repeated"),
    (lambda d: d["items"][5].update(doc_types=["sales_invoice"]), "no automatic matching"),
    (lambda d: d["facts"][0].update(question="Bank accounts"), "must be a question"),
])
def test_a_template_with_any_defect_is_refused_whole(change, why):
    probs = bad(change)
    assert any(why in p for p in probs), probs


def test_identity_is_the_content_and_an_item_hash_moves_only_with_that_item():
    d = copy.deepcopy(VAT.content); d["items"][0]["label"] = "Sales invoices issued in this quarter"
    t2 = T.from_dict(d)
    assert t2.sha256 != VAT.sha256 and t2.item_sha("sales_invoices") != VAT.item_sha("sales_invoices")
    assert t2.item_sha("purchase_invoices") == VAT.item_sha("purchase_invoices")
    assert T.from_dict(copy.deepcopy(VAT.content)).sha256 == VAT.sha256


# ============================================================================================ periods
@pytest.mark.parametrize("start,end,ok_", [
    (D(2025, 4, 6), D(2026, 4, 5), True), (D(2025, 4, 5), D(2026, 4, 4), False), (D(2025, 4, 6), D(2026, 4, 6), False),
    (D(2025, 4, 1), D(2026, 3, 31), False), (D(2023, 4, 6), D(2024, 4, 5), True), (D(2025, 4, 5), D(2026, 4, 5), False)])
def test_a_tax_year_is_6_april_to_5_april_and_nothing_else(start, end, ok_):
    assert (P.period_problems("uk_tax_year", Range(start, end)) == []) is ok_


@pytest.mark.parametrize("start,end,ok_", [
    (D(2026, 1, 1), D(2026, 3, 31), True), (D(2025, 12, 1), D(2026, 2, 28), True), (D(2023, 12, 1), D(2024, 2, 29), True),
    (D(2023, 12, 1), D(2024, 2, 28), False), (D(2026, 1, 2), D(2026, 3, 31), False), (D(2026, 1, 1), D(2026, 1, 31), False)])
def test_a_vat_quarter_is_three_whole_months_including_leap_februaries(start, end, ok_):
    assert (P.period_problems("vat_quarter", Range(start, end)) == []) is ok_


def test_a_company_period_is_at_most_18_months():
    assert P.period_problems("company_period", Range(D(2025, 1, 1), D(2026, 6, 30))) == []
    assert P.period_problems("company_period", Range(D(2025, 1, 1), D(2026, 7, 1))) == ["company_period_longer_than_18_months"]
    assert P.period_problems("company_period", Range(D(2025, 3, 1), D(2025, 3, 1))) == []


def test_months_clip_to_their_last_day():
    assert P.add_months(D(2024, 1, 31), 1) == D(2024, 2, 29) and P.add_months(D(2025, 1, 31), 1) == D(2025, 2, 28) and P.add_months(D(2025, 11, 30), 3) == D(2026, 2, 28)


def test_gaps_are_exact_to_the_day_and_touching_ranges_merge():
    p = Range(D(2024, 1, 1), D(2024, 3, 31))
    cov = [Range(D(2024, 1, 1), D(2024, 1, 31)), Range(D(2024, 2, 1), D(2024, 2, 28)), Range(D(2024, 3, 2), D(2024, 4, 30))]
    assert P.gaps(p, cov) == [Range(D(2024, 2, 29), D(2024, 3, 1))]                         # leap day plus 1 March
    assert P.months_touched(P.gaps(p, cov)) == ["2024-02", "2024-03"]
    assert P.gaps(p, []) == [p] and P.gaps(p, [Range(D(2023, 1, 1), D(2025, 1, 1))]) == []
    assert P.merge([Range(D(2024, 2, 1), D(2024, 2, 29)), Range(D(2024, 1, 1), D(2024, 1, 31))]) == [Range(D(2024, 1, 1), D(2024, 2, 29))]
    assert P.merge([Range(D(2024, 1, 1), D(2024, 1, 30)), Range(D(2024, 2, 1), D(2024, 2, 2))]) == [Range(D(2024, 1, 1), D(2024, 1, 30)), Range(D(2024, 2, 1), D(2024, 2, 2))]


def test_placement_of_an_ambiguous_date_is_never_decided_by_one_reading():
    q = Range(D(2026, 1, 1), D(2026, 3, 31))
    assert P.placement([D(2026, 2, 3), D(2026, 3, 2)], q) == "inside"
    assert P.placement([D(2026, 3, 4), D(2026, 4, 3)], q) == "straddles"
    assert P.placement([D(2025, 12, 1)], q) == "outside" and P.placement([], q) == "unknown"


# ============================================================================================ names (decision 5)
@pytest.mark.parametrize("a,b,same", [("Marlowe Trading Ltd", "MARLOWE TRADING LIMITED", True), ("Brook & Hale", "Brook and Hale", True),
                                      ("Marlowe Trading Ltd.", "Marlowe  Trading Ltd", True), ("Ha1den Tools", "Halden Tools", False),
                                      ("Marlowe Trading", "Marlowe Trading Ltd", False), ("", "x", False)])
def test_names_match_exactly_after_tidying_never_fuzzily(a, b, same):
    assert names.matches(a, [b]) is same


# ============================================================================================ the scenarios
def full_pack():
    return [stmt("s1", D(2026, 1, 1), D(2026, 1, 31)), stmt("s2", D(2026, 2, 1), D(2026, 2, 28)), stmt("s3", D(2026, 3, 1), D(2026, 3, 31)),
            inv("p1", D(2026, 2, 3)), inv("x1", D(2026, 1, 9), kind="sales_invoice", to="Ashby Surveyors")]


def test_an_empty_job_is_all_missing_and_nothing_is_complete():
    r = run([])
    assert states(r) == {"sales_invoices": "missing", "purchase_invoices": "missing", BANK: "missing", "credit_notes": "not_applicable",
                         "flat_rate_turnover": "not_applicable", "retail_takings": "not_applicable"}
    assert all("none_received" in i["reasons"] for i in r["items"] if i["state"] == "missing")


def test_a_complete_pack_completes_coverage_but_sets_wait_for_a_practitioner():
    r = run(full_pack())
    s = states(r)
    assert s[BANK] == "complete" and item(r, BANK)["gaps"] == []
    assert s["purchase_invoices"] == "unclear" and "awaiting_set_confirmation" in item(r, "purchase_invoices")["reasons"]          # decision 3
    assert s["sales_invoices"] == "unclear" and item(r, "sales_invoices")["candidates"][0]["problems"] == ["client_not_checkable"]   # issuer is not extracted
    d = [decide(VAT, "purchase_invoices", "confirm_set_complete")]
    r2 = run(full_pack(), decisions=d)
    assert states(r2)["purchase_invoices"] == "complete"
    r3 = run(full_pack(), decisions=d + [decide(VAT, "sales_invoices", "confirm_set_complete", 3)], links=[accept(VAT, "sales_invoices", "x1", 2)])
    assert states(r3)["sales_invoices"] == "complete" and item(r3, "sales_invoices")["evidence"][0]["by"] == "person"


def test_a_missing_month_is_named_to_the_day():
    docs = [stmt("s1", D(2026, 1, 1), D(2026, 1, 31)), stmt("s3", D(2026, 3, 1), D(2026, 3, 31))]
    i = item(run(docs), BANK)
    assert i["state"] == "missing" and i["gaps"] == [{"start": "2026-02-01", "end": "2026-02-28"}] and i["gap_months"] == ["2026-02"]
    assert "1 February 2026 to 28 February 2026" in i["explanation"] and "1 February 2026 to 28 February 2026" in i["request"]


def test_a_partial_month_is_a_gap_and_a_statement_spanning_months_counts_once():
    docs = [stmt("s1", D(2025, 12, 15), D(2026, 2, 14)), stmt("s2", D(2026, 2, 16), D(2026, 3, 31))]
    i = item(run(docs), BANK)
    assert i["state"] == "missing" and i["gaps"] == [{"start": "2026-02-15", "end": "2026-02-15"}] and "partial_coverage" in i["reasons"]


def test_overlapping_and_duplicate_statements_do_not_change_coverage():
    a = [stmt("s1", D(2026, 1, 1), D(2026, 2, 10)), stmt("s2", D(2026, 2, 1), D(2026, 3, 31))]
    b = a + [stmt("s3", D(2026, 1, 5), D(2026, 1, 20)), stmt("s4", D(2026, 1, 1), D(2026, 2, 10), upload="duplicate")]
    assert item(run(a), BANK)["state"] == item(run(b), BANK)["state"] == "complete"
    assert "s4" not in [e["document"] for e in item(run(b), BANK)["evidence"]]
    assert {"id": "s4", "filename": "statement_s4.pdf", "why": "duplicate", "duplicate_of": None} in run(b)["documents"]["not_counted"]


def test_out_of_period_documents_never_complete_anything_r1():
    docs = [inv("p1", D(2025, 12, 31)), inv("p2", D(2026, 4, 1)), stmt("s1", D(2025, 10, 1), D(2025, 12, 31))]
    r = run(docs, decisions=[decide(VAT, "purchase_invoices", "confirm_set_complete")])
    assert states(r)["purchase_invoices"] == "missing" and "only_outside_period" in item(r, "purchase_invoices")["reasons"]
    assert states(r)[BANK] == "missing" and "only_outside_period" in item(r, BANK)["reasons"]
    assert any(n["code"] == "set_confirmed_with_no_accepted_document" for n in r["notices"])


def test_the_tax_year_boundary_5_and_6_april():
    t = SA
    f = {"bank_accounts": ["Main"], "accounting_method": "cash_basis", "has_employment_income": False, "has_investment_income": False,
         "is_cis_subcontractor": False, "vat_registered": False}
    docs = [inv("e0", D(2025, 4, 5), kind="purchase_receipt"), inv("e1", D(2025, 4, 6), kind="purchase_receipt"), inv("e2", D(2026, 4, 5), kind="purchase_receipt"),
            inv("e3", D(2026, 4, 6), kind="purchase_receipt")]
    i = item(E.evaluate(t, job(docs, period=TY, facts=f)), "expense_receipts")
    assert {e["document"] for e in i["evidence"]} == {"e1", "e2"}
    assert {c["document"]: c["problems"] for c in i["candidates"]} == {"e0": ["outside_period"], "e3": ["outside_period"]}
    bad = E.evaluate(t, job(docs, period=Range(D(2025, 4, 1), D(2026, 3, 31)), facts=f))
    assert all(x["state"] != "complete" for x in bad["items"]) and bad["period"]["shape_problems"] == ["tax_year_must_start_6_april"]


def test_an_ambiguous_date_across_the_boundary_goes_to_a_person_and_one_inside_does_not():
    across = inv("p1", D(2026, 3, 4), alternatives=[D(2026, 4, 3)], status="needs_review")
    inside = inv("p2", D(2026, 2, 3), alternatives=[D(2026, 3, 2)])
    i = item(run([across, inside]), "purchase_invoices")
    probs = {c["document"]: c["problems"] for c in i["candidates"]}
    assert "date_ambiguous_across_period_boundary" in probs["p1"]
    assert [e["document"] for e in i["evidence"]] == ["p2"]


def test_wrong_client_and_ocr_damaged_names_are_never_accepted_automatically():
    docs = [inv("p1", D(2026, 2, 3), to="Ridgeway Plumbing Ltd"), inv("p2", D(2026, 2, 4), to="Mar1owe Trading Ltd"),
            stmt("s1", D(2026, 1, 1), D(2026, 3, 31), to="Orchard Lane Cafe Ltd")]
    r = run(docs)
    pi = item(r, "purchase_invoices")
    assert pi["state"] == "unclear" and not pi["evidence"] and all("possible_wrong_client" in c["problems"] for c in pi["candidates"])
    assert item(r, BANK)["state"] == "unclear" and not item(r, BANK)["evidence"]


def test_an_alias_lets_a_trading_name_match():
    r = run([inv("p1", D(2026, 2, 3), to="Marlowe Coffee")], names=(CLIENT, "Marlowe Coffee"))
    assert [e["document"] for e in item(r, "purchase_invoices")["evidence"]] == ["p1"]


def test_an_amended_document_replaces_the_original_through_people_not_by_guessing():
    old, new = stmt("s1", D(2026, 1, 1), D(2026, 3, 15)), stmt("s2", D(2026, 1, 1), D(2026, 3, 31), fname="statement_amended.pdf")
    r = run([old, new], auto=False, links=[reject(VAT, "bank_statements", "s1", 1, BANK), accept(VAT, "bank_statements", "s2", 2, BANK)])
    i = item(r, BANK)
    assert i["state"] == "complete" and [e["document"] for e in i["evidence"]] == ["s2"] and i["rejected"] == ["s1"]
    later = run([old, new], auto=False, links=[accept(VAT, "bank_statements", "s1", 1, BANK), reject(VAT, "bank_statements", "s1", 2, BANK)])
    assert item(later, BANK)["state"] != "complete", "the latest decision on a document wins"


def test_with_the_policy_off_nothing_completes_without_a_person():
    r = run(full_pack(), auto=False)
    assert all(i["state"] != "complete" for i in r["items"])
    assert all(c["problems"] == ["awaiting_review"] for c in item(r, BANK)["candidates"])


def test_partial_completion_names_what_remains():
    docs = [stmt("s1", D(2026, 1, 1), D(2026, 2, 28)), inv("p1", D(2026, 2, 3))]
    r = run(docs, decisions=[decide(VAT, "purchase_invoices", "confirm_set_complete")])
    assert states(r) == {"sales_invoices": "missing", "purchase_invoices": "complete", BANK: "missing", "credit_notes": "not_applicable",
                         "flat_rate_turnover": "not_applicable", "retail_takings": "not_applicable"}
    assert item(r, BANK)["gaps"] == [{"start": "2026-03-01", "end": "2026-03-31"}]


def test_waivers_and_not_applicable_need_a_person_and_can_be_reopened():
    r = run([], decisions=[decide(VAT, "sales_invoices", "waive", 1), decide(VAT, "purchase_invoices", "not_applicable", 2)])
    assert states(r)["sales_invoices"] == "waived" and states(r)["purchase_invoices"] == "not_applicable"
    assert item(r, "sales_invoices")["decision"]["reason"] == "reason given by a person"
    r2 = run([], decisions=[decide(VAT, "sales_invoices", "waive", 1), decide(VAT, "sales_invoices", "reopen", 2)])
    assert states(r2)["sales_invoices"] == "missing"


def test_confirming_a_set_is_only_for_sets():
    r = run(full_pack(), decisions=[decide(VAT, "bank_statements", "confirm_set_complete", 1, BANK)])
    assert any(n["code"] == "decision_not_valid_for_item" for n in r["notices"])


def test_a_rule_update_keeps_decisions_only_for_identical_items():
    d = copy.deepcopy(VAT.content)
    d["items"][0]["label"] = "Every sales invoice issued in the quarter"          # sales_invoices changes; purchase_invoices does not
    v2 = T.from_dict(d)
    decs = [decide(VAT, "sales_invoices", "waive", 1), decide(VAT, "purchase_invoices", "waive", 2)]
    r = E.evaluate(v2, job([], decisions=decs))
    assert states(r)["sales_invoices"] == "missing" and states(r)["purchase_invoices"] == "waived"
    assert {"code": "decision_from_other_item_version_not_applied", "item": "sales_invoices", "action": "waive"} in r["notices"]
    assert r["template"]["sha256"] == v2.sha256 != VAT.sha256


def test_an_unanswered_question_is_unclear_never_silently_not_applicable():
    r = run([], facts={"bank_accounts": ["Main current account"]})
    for k in ("credit_notes", "flat_rate_turnover", "retail_takings"):
        assert states(r)[k] == "unclear" and item(r, k)["question"]["question"].endswith("?")
    assert {q["fact"] for q in r["questions"]} == {"issued_credit_notes", "vat_scheme"}


def test_unknown_bank_accounts_cap_full_coverage_at_unclear():
    docs = [stmt("s1", D(2026, 1, 1), D(2026, 3, 31))]
    r = run(docs, facts={"issued_credit_notes": False, "vat_scheme": "standard"})
    i = item(r, "bank_statements")
    assert i["key"] == "bank_statements" and i["state"] == "unclear" and "accounts_not_confirmed" in i["reasons"]


def test_two_accounts_need_a_person_to_say_which_statement_is_which():
    f = {**VAT_FACTS, "bank_accounts": ["Current", "Savings"]}
    docs = [stmt("s1", D(2026, 1, 1), D(2026, 3, 31))]
    r = run(docs, facts=f)
    assert {k: v for k, v in states(r).items() if k.startswith("bank")} == {"bank_statements@current": "unclear", "bank_statements@savings": "unclear"}
    assert all("statement_needs_account" in c["problems"] for k in ("bank_statements@current",) for c in item(r, k)["candidates"])
    r2 = run(docs, facts=f, links=[accept(VAT, "bank_statements", "s1", 1, "bank_statements@current")])
    assert states(r2)["bank_statements@current"] == "complete" and states(r2)["bank_statements@savings"] == "missing", "assigned to current, so not savings'"


def test_documents_still_being_read_or_unreadable_stop_a_missing_item_being_chased():
    for d in (pending("u1"), pending("u2", upload="quarantined", state=None), pending("u3", state="failed_recoverable"), pending("u4", upload="needs_attention", state=None)):
        r = run([d])
        assert states(r)["sales_invoices"] == "unclear", d
    assert "documents_could_not_be_read" in item(run([pending("u3", state="failed_recoverable")]), "sales_invoices")["reasons"]
    assert states(run([pending("u5", upload="rejected", state=None)]))["sales_invoices"] == "missing", "a refused file is not a pending document"


def test_a_missing_vat_number_is_information_and_never_changes_the_state_r10():
    with_no = run([inv("p1", D(2026, 2, 3), vat=False)], decisions=[decide(VAT, "purchase_invoices", "confirm_set_complete")])
    with_yes = run([inv("p1", D(2026, 2, 3), vat=True)], decisions=[decide(VAT, "purchase_invoices", "confirm_set_complete")])
    assert states(with_no) == states(with_yes)
    i = item(with_no, "purchase_invoices")
    assert i["flags"] == [{"code": "no_vat_number_visible", "document": "p1", "filename": "purchase_invoice_p1.pdf"}]
    assert "For information" in i["explanation"] and "reclaim" not in i["explanation"].lower()


def test_a_persons_acceptance_counts_and_what_the_check_would_have_said_stays_visible():
    r = run([inv("p1", D(2025, 12, 30))], auto=False, links=[accept(VAT, "purchase_invoices", "p1")])
    i = item(r, "purchase_invoices")
    assert [e["document"] for e in i["evidence"]] == ["p1"] and i["flags"][0]["code"] == "accepted_by_a_person_despite"
    assert "outside_period" in i["flags"][0]["problems"] and "accepted by a person although" in i["explanation"]


def test_a_link_to_a_duplicate_or_from_another_item_version_counts_for_nothing():
    dup = inv("p9", D(2026, 2, 3), upload="duplicate")
    r = run([dup], auto=False, links=[accept(VAT, "purchase_invoices", "p9")])
    assert not item(r, "purchase_invoices")["evidence"]
    stale = E.Link("purchase_invoices", "p1", "accept", "0" * 64, "x", "u", 1)
    r2 = run([inv("p1", D(2026, 2, 3))], auto=False, links=[stale])
    assert not item(r2, "purchase_invoices")["evidence"] and any(n["code"] == "link_from_other_item_version_not_applied" for n in r2["notices"])


def test_manual_items_are_requested_and_completed_by_people():
    m = [{"key": "manual_hire_purchase", "label": "Hire purchase agreement for the van", "request": "the hire purchase agreement for the van", "severity": "blocker"}]
    r = run([inv("p1", D(2026, 2, 3))], manual=m)
    assert states(r)["manual_hire_purchase"] == "missing" and item(r, "manual_hire_purchase")["source"]["id"] == "practice"
    s = T.sha256(E.manual_item(m[0]))
    r2 = run([inv("p1", D(2026, 2, 3))], manual=m, links=[E.Link("manual_hire_purchase", "p1", "accept", s, "this is it", "u", 1)])
    assert states(r2)["manual_hire_purchase"] == "complete"


def test_a_nonstandard_vat_period_needs_a_stated_reason():
    month = Range(D(2026, 1, 1), D(2026, 1, 31))
    docs = [stmt("s1", D(2026, 1, 1), D(2026, 1, 31))]
    assert item(run(docs, period=month), BANK)["state"] == "unclear"
    assert item(run(docs, period=month, facts={**VAT_FACTS, "nonstandard_period_reason": "monthly VAT returns"}), BANK)["state"] == "complete"


def test_requests_are_built_from_structured_facts_only():
    r = run([stmt("s1", D(2026, 1, 1), D(2026, 1, 31))])
    assert item(r, BANK)["request"] == "bank statements for Main current account covering 1 February 2026 to 31 March 2026"
    assert item(r, "sales_invoices")["request"] == "copies of the sales invoices the business issued between 1 January 2026 and 31 March 2026"


def test_the_result_says_what_it_cannot_know():
    r = run([])
    assert "cannot tell whether every invoice" in r["limits"] and r["template"]["practitioner_reviewed"] is False
    assert "Not tax advice" in r["template"]["notice"]


def test_the_engine_is_deterministic():
    docs = full_pack()
    assert run(docs) == run(list(reversed(docs)))


def test_a_statement_assigned_to_one_account_is_not_a_candidate_for_the_other():
    f = {**VAT_FACTS, "bank_accounts": ["Current", "Savings"]}
    docs = [stmt("s1", D(2026, 1, 1), D(2026, 3, 31))]
    r = run(docs, facts=f, links=[accept(VAT, "bank_statements", "s1", 1, "bank_statements@current")])
    assert item(r, "bank_statements@savings")["state"] == "missing" and item(r, "bank_statements@savings")["candidates"] == []


def test_a_document_a_person_has_decided_about_no_longer_holds_items_back():
    failed = pending("u3", state="failed_recoverable")
    assert states(run([failed]))["sales_invoices"] == "unclear"
    r = run([failed], links=[reject(VAT, "purchase_invoices", "u3")])
    assert states(r)["sales_invoices"] == "missing" and r["documents"]["could_not_be_read"] == ["u3"]


def test_a_month_nothing_covers_is_missing_even_before_review():
    docs = [stmt("s1", D(2026, 1, 1), D(2026, 1, 31)), stmt("s3", D(2026, 3, 1), D(2026, 3, 31))]
    i = item(run(docs, auto=False), BANK)
    assert i["state"] == "missing" and i["nothing_received_for"] == [{"start": "2026-02-01", "end": "2026-02-28"}]
    assert "1 February 2026 to 28 February 2026" in i["request"]
    j = item(run([stmt("s1", D(2026, 1, 1), D(2026, 3, 31))], auto=False), BANK)
    assert j["state"] == "unclear" and j["nothing_received_for"] == [], "a statement waiting for review could fill every gap"


def test_an_unchecked_date_is_never_accepted_automatically():
    i = item(run([inv("p1", D(2026, 2, 3), status="needs_review")]), "purchase_invoices")
    assert not i["evidence"] and i["candidates"][0]["problems"] == ["addressee_not_checked", "date_not_checked"]
    d = E.Document("p2", "x.pdf", "clean", "extracted", "purchase_invoice", {"addressed_to": E.Field("verified", text=CLIENT), "document_date": E.Field("needs_review", date=D(2026, 2, 3))})
    j = item(run([d]), "purchase_invoices")
    assert not j["evidence"] and j["candidates"][0]["problems"] == ["date_not_checked"]


def test_a_statement_running_past_the_period_counts_only_inside_it():
    i = item(run([stmt("s1", D(2025, 11, 15), D(2026, 4, 20))]), BANK)
    assert i["state"] == "complete" and i["evidence"][0]["coverage"] == {"start": "2026-01-01", "end": "2026-03-31"}
