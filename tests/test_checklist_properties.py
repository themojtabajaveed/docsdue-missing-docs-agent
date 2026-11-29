"""Properties of the checklist engine over thousands of generated packs (Hypothesis): the safety rules hold for EVERY input, not just the ones a
person thought of. Run: make test-checklist-properties.

  1. Only good evidence completes: every piece of evidence behind a complete item is a person's current acceptance on this exact item
     definition, or (with the practice policy on) a released, read document of the right type that passed every automatic check.
  2. Adding a duplicate, out-of-period, wrong-client, refused or unread document never changes whether any item is complete.
  3. With the policy off, nothing is complete without a person.
  4. Coverage arithmetic: gaps are disjoint, inside the period, and together with the accepted coverage they make exactly the period.
  5. Unknown stays unclear: an unanswered question or an unaccepted period shape never yields complete.
  6. A rule change: decisions and links recorded on another definition of an item count for nothing.
  7. Order of documents, links and decisions in the input does not matter; the same input gives the same output."""
import copy, dataclasses, datetime as dt, random
from hypothesis import HealthCheck, given, settings, strategies as st
from requirements import engine as E, names, periods as P, template as T
from requirements.periods import Range
from checklist_support import CLIENT, VAT, SA

D = dt.date
SET = settings(max_examples=400, deadline=None, suppress_health_check=[HealthCheck.too_slow, HealthCheck.data_too_large])
KINDS = ["bank_statement", "purchase_invoice", "purchase_receipt", "sales_invoice", "credit_note", "income_summary", "other"]
NAMES = [CLIENT, "MARLOWE TRADING LIMITED", "Mar1owe Trading Ltd", "Ridgeway Plumbing Ltd", None]
STATUS = ["verified", "verified", "verified", "needs_review", "absent", "confirmed", "corrected"]


def quarter(y, m):
    s = D(y, m, 1); return Range(s, P.month_end(P.add_months(s, 2)))


@st.composite
def a_date(draw, period):
    off = draw(st.integers(-45, (period.end - period.start).days + 45))
    return period.start + dt.timedelta(days=off)


@st.composite
def a_doc(draw, i, period):
    kind = draw(st.sampled_from(KINDS))
    upload = draw(st.sampled_from(["clean"] * 6 + ["duplicate", "rejected", "quarantined", "needs_attention"]))
    state = draw(st.sampled_from(["extracted"] * 4 + ["needs_review", "reviewed", "pending", "failed_recoverable", None])) if upload == "clean" else None
    fields = {}
    if state in E.READ_EXTRACTION:
        to = draw(st.sampled_from(NAMES))
        fields["addressed_to"] = E.Field("absent") if to is None else E.Field(draw(st.sampled_from(STATUS[:4] + STATUS[5:])), text=to)
        if kind == "bank_statement":
            a, b = draw(a_date(period)), draw(a_date(period))
            fields["period_start"] = E.Field(draw(st.sampled_from(STATUS)), date=min(a, b) if draw(st.booleans()) else a)
            fields["period_end"] = E.Field(draw(st.sampled_from(STATUS)), date=max(a, b))
            if fields["period_start"].status == "absent": fields["period_start"] = E.Field("absent")
            if fields["period_end"].status == "absent": fields["period_end"] = E.Field("absent")
        else:
            d = draw(a_date(period)); alt = (draw(a_date(period)),) if draw(st.integers(0, 5)) == 0 else ()
            stt = draw(st.sampled_from(STATUS))
            fields["document_date"] = E.Field("absent") if stt == "absent" else E.Field(stt, date=d, alternatives=alt)
    return E.Document(f"d{i:03d}", f"file_{i}.pdf", upload, state, kind if state in E.READ_EXTRACTION else None, fields,
                      draw(st.sampled_from([True, False, None])), None)


def unit_keys(t, facts):
    out = []
    for it in t.items:
        if it["kind"] == "coverage" and isinstance(facts.get("bank_accounts"), list) and facts["bank_accounts"]:
            out += [(f"{it['key']}@{E.slug(a)}", it["key"]) for a in facts["bank_accounts"]]
        else: out.append((it["key"], it["key"]))
    return out


@st.composite
def a_job(draw, t=VAT):
    period = quarter(draw(st.integers(2023, 2027)), draw(st.integers(1, 12)))
    facts = {}
    if draw(st.integers(0, 4)): facts["bank_accounts"] = draw(st.sampled_from([["Main current account"], ["Current", "Savings"]]))
    if draw(st.integers(0, 4)): facts["issued_credit_notes"] = draw(st.booleans())
    if draw(st.integers(0, 4)): facts["vat_scheme"] = draw(st.sampled_from(["standard", "flat_rate", "retail", "cash_accounting"]))
    docs = tuple(draw(a_doc(i, period)) for i in range(draw(st.integers(0, 14))))
    keys = unit_keys(t, facts)
    links, decs, seq = [], [], 0
    for _ in range(draw(st.integers(0, 8))):
        if not docs: break
        seq += 1
        uk, ik = draw(st.sampled_from(keys)); d = draw(st.sampled_from(docs))
        sha = t.item_sha(ik) if draw(st.integers(0, 6)) else "f" * 64
        links.append(E.Link(uk, d.id, draw(st.sampled_from(["accept", "accept", "reject"])), sha, "r", "u", seq))
    for _ in range(draw(st.integers(0, 4))):
        seq += 1
        uk, ik = draw(st.sampled_from(keys))
        sha = t.item_sha(ik) if draw(st.integers(0, 6)) else "f" * 64
        decs.append(E.Decision(uk, draw(st.sampled_from(E.DECISIONS)), sha, "r", "u", seq))
    return E.Job(period, (CLIENT,), facts, docs, tuple(links), tuple(decs), draw(st.booleans()))


OK = ("verified", "confirmed", "corrected")


def passes_every_check_independently(d, it, job):
    """An oracle written apart from engine.assess: what automatic acceptance must have checked."""
    p = job.period
    assert d.upload_state == "clean" and d.extraction_state in E.READ_EXTRACTION and d.doc_type in it["doc_types"]
    assert it["party"] == "addressed_to" and it["dated"] in ("in_period", "coverage"), "issuer / unverifiable / not_checked are a person's call"
    a = d.fields["addressed_to"]
    assert a.status in OK and names.matches(a.text, job.client_names)
    def reads(f): return [f.date] if f.status in ("confirmed", "corrected") else [f.date, *f.alternatives]
    if it["dated"] == "in_period":
        f = d.fields["document_date"]
        assert f.status in OK and f.date is not None and all(p.start <= x <= p.end for x in reads(f))
    else:
        s, e = d.fields["period_start"], d.fields["period_end"]
        assert s.status in OK and e.status in OK and len(reads(s)) == len(reads(e)) == 1 and s.date <= e.date and s.date <= p.end and e.date >= p.start


def current_links(t, job):
    latest = {}
    for l in sorted(job.links, key=lambda l: l.seq): latest[(l.item, l.document)] = l
    return latest


# ---------------------------------------------------------------- 1, 3
@SET
@given(a_job())
def test_only_good_evidence_completes_anything(job):
    t = VAT
    r = E.evaluate(t, job)
    latest = current_links(t, job)
    by = {d.id: d for d in job.documents}
    for it in r["items"]:
        for ev in it["evidence"]:
            d = by[ev["document"]]
            assert d.upload_state == "clean"
            if ev["by"] == "person":
                l = latest[(it["key"], d.id)]
                assert l.action == "accept" and l.item_sha == it["item_sha256"]
            else:
                assert ev["by"] == "practice_policy" and job.auto_accept
                tit = next(x for x in t.items if x["key"] == it["item"])
                passes_every_check_independently(d, tit, job)
        if it["state"] == "complete":
            assert it["evidence"], it
            if not job.auto_accept: assert all(e["by"] == "person" for e in it["evidence"])


# ---------------------------------------------------------------- 2
def bad_docs(job, base_id=900):
    p = job.period
    out = [E.Document(f"z{base_id}", "dup.pdf", "duplicate", None, None, {}, None, "d000"),
           E.Document(f"z{base_id+1}", "refused.pdf", "rejected", None, None, {}, None, None),
           E.Document(f"z{base_id+2}", "unread.pdf", "clean", "pending"),
           E.Document(f"z{base_id+3}", "quarantined.pdf", "quarantined", None)]
    for k in ("purchase_invoice", "sales_invoice", "credit_note"):
        out.append(E.Document(f"z{base_id+4}{k[0]}", "old.pdf", "clean", "extracted", k,
                              {"addressed_to": E.Field("verified", text=CLIENT), "document_date": E.Field("verified", date=p.start - dt.timedelta(days=1))}))
        out.append(E.Document(f"z{base_id+5}{k[0]}", "other.pdf", "clean", "extracted", k,
                              {"addressed_to": E.Field("verified", text="Ridgeway Plumbing Ltd"), "document_date": E.Field("verified", date=p.start)}))
    out.append(E.Document(f"z{base_id+6}", "oldstmt.pdf", "clean", "extracted", "bank_statement",
                          {"addressed_to": E.Field("verified", text=CLIENT), "period_start": E.Field("verified", date=p.start - dt.timedelta(days=40)),
                           "period_end": E.Field("verified", date=p.start - dt.timedelta(days=1))}))
    out.append(E.Document(f"z{base_id+7}", "otherstmt.pdf", "clean", "extracted", "bank_statement",
                          {"addressed_to": E.Field("verified", text="Ridgeway Plumbing Ltd"), "period_start": E.Field("verified", date=p.start),
                           "period_end": E.Field("verified", date=p.end)}))
    return out


def with_sets_confirmed(job):
    """The hardest case for rule 2: every set already confirmed by a practitioner, so one wrongly accepted document would complete it."""
    seq = max([0, *(l.seq for l in job.links), *(d.seq for d in job.decisions)])
    extra = tuple(E.Decision(i["key"], "confirm_set_complete", VAT.item_sha(i["key"]), "confirmed", "u", seq + n + 1)
                  for n, i in enumerate(x for x in VAT.items if x["kind"] == "collection"))
    return dataclasses.replace(job, decisions=job.decisions + extra)


@SET
@given(a_job(), st.data(), st.booleans())
def test_adding_a_bad_document_never_changes_completeness(job, data, confirmed):
    if confirmed: job = with_sets_confirmed(job)
    before = {i["key"]: i["state"] for i in E.evaluate(VAT, job)["items"]}
    extra = data.draw(st.lists(st.sampled_from(bad_docs(job)), min_size=1, max_size=4, unique_by=lambda d: d.id))
    after = {i["key"]: i["state"] for i in E.evaluate(VAT, dataclasses.replace(job, documents=job.documents + tuple(extra)))["items"]}
    for k in before:
        assert (before[k] == "complete") == (after[k] == "complete"), (k, before[k], after[k], [d.filename for d in extra])


# ---------------------------------------------------------------- 4
@SET
@given(a_job())
def test_coverage_arithmetic_is_exact(job):
    r = E.evaluate(VAT, job)
    days = (job.period.end - job.period.start).days + 1
    for it in r["items"]:
        if it["kind"] != "coverage" or it["state"] in ("not_applicable", "waived"): continue
        gaps = [Range(D.fromisoformat(g["start"]), D.fromisoformat(g["end"])) for g in it["gaps"]]
        cov = [Range(D.fromisoformat(e["coverage"]["start"]), D.fromisoformat(e["coverage"]["end"])) for e in it["evidence"] if e["coverage"]]
        gap_days = set(); cov_days = set()
        for g in gaps:
            assert job.period.start <= g.start <= g.end <= job.period.end
            gap_days |= {g.start + dt.timedelta(n) for n in range(g.days)}
        for c in cov: cov_days |= {c.start + dt.timedelta(n) for n in range(c.days)}
        assert sum(g.days for g in gaps) == len(gap_days), "gaps overlap"
        assert not (gap_days & cov_days) and len(gap_days | cov_days) == days
        if it["state"] == "complete": assert not gaps


# ---------------------------------------------------------------- 5
@SET
@given(a_job(), st.integers(-3, 3))
def test_unknown_stays_unclear(job, shift):
    r = E.evaluate(VAT, job)
    for it in r["items"]:
        if it["question"]: assert it["state"] == "unclear"
    if shift:   # move the end date: a VAT quarter is no longer three whole months
        odd = dataclasses.replace(job, period=Range(job.period.start, job.period.end + dt.timedelta(days=shift)))
        r2 = E.evaluate(VAT, odd)
        if not r2["period"]["shape_accepted"]: assert all(i["state"] != "complete" for i in r2["items"])


# ---------------------------------------------------------------- 6
@SET
@given(a_job(), st.data())
def test_a_changed_item_ignores_what_was_decided_on_its_old_definition(job, data):
    k = data.draw(st.sampled_from([i["key"] for i in VAT.items]))
    d = copy.deepcopy(VAT.content)
    next(i for i in d["items"] if i["key"] == k)["label"] += " (revised)"
    v2 = T.from_dict(d)
    r2 = {i["key"]: i for i in E.evaluate(v2, job)["items"]}
    stripped = dataclasses.replace(job, links=tuple(l for l in job.links if l.item.split("@")[0] != k), decisions=tuple(x for x in job.decisions if x.item.split("@")[0] != k))
    r3 = {i["key"]: i for i in E.evaluate(v2, stripped)["items"]}
    for key in r2:
        if r2[key]["item"] == k:
            assert (r2[key]["state"], r2[key]["evidence"], r2[key]["decision"]) == (r3[key]["state"], r3[key]["evidence"], r3[key]["decision"])


# ---------------------------------------------------------------- 7
@SET
@given(a_job(), st.randoms(use_true_random=False))
def test_input_order_does_not_matter_and_the_same_input_gives_the_same_output(job, rnd):
    a = E.evaluate(VAT, job)
    docs, links, decs = list(job.documents), list(job.links), list(job.decisions)
    rnd.shuffle(docs); rnd.shuffle(links); rnd.shuffle(decs)
    b = E.evaluate(VAT, dataclasses.replace(job, documents=tuple(docs), links=tuple(links), decisions=tuple(decs)))
    assert a == b == E.evaluate(VAT, job)


# ---------------------------------------------------------------- periods on their own
@SET
@given(st.dates(D(2000, 1, 1), D(2100, 1, 1)), st.integers(0, 800), st.lists(st.tuples(st.integers(-100, 900), st.integers(0, 400)), max_size=8))
def test_gaps_and_merge_agree_with_counting_days(start, length, spans):
    p = Range(start, start + dt.timedelta(days=length))
    cov = [Range(start + dt.timedelta(days=a), start + dt.timedelta(days=a + n)) for a, n in spans]
    gaps = P.gaps(p, cov)
    pd = {p.start + dt.timedelta(n) for n in range(p.days)}
    cd = set().union(*({c.start + dt.timedelta(n) for n in range(c.days)} for c in cov)) if cov else set()
    gd = set().union(*({g.start + dt.timedelta(n) for n in range(g.days)} for g in gaps)) if gaps else set()
    assert gd == pd - cd
    m = P.merge(cov)
    assert all(m[i].end + dt.timedelta(1) < m[i + 1].start for i in range(len(m) - 1))


@SET
@given(st.integers(1990, 2100))
def test_every_tax_year_has_365_or_366_days_and_includes_a_leap_day_only_when_due(y):
    ty = Range(D(y, 4, 6), D(y + 1, 4, 5))
    assert P.period_problems("uk_tax_year", ty) == []
    leap = (y + 1) % 4 == 0 and ((y + 1) % 100 != 0 or (y + 1) % 400 == 0)
    assert ty.days == (366 if leap else 365)


@SET
@given(a_job(SA))
def test_the_sa_template_keeps_the_same_rules(job):
    # the regression templates run through the same engine; the period is a VAT-shaped quarter, so nothing may complete
    r = E.evaluate(SA, job)
    assert not r["period"]["shape_accepted"] and all(i["state"] != "complete" for i in r["items"])
