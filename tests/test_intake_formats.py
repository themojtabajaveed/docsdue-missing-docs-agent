"""Intake format validation (src/intake/formats.py), by content only. Part of: make test-intake. No database, no network."""
import csv, io
import pytest
import intake_fixtures as X
from intake import formats as F
from intake.csvsafe import safe_intake_cell


@pytest.mark.parametrize("name,factory,ok,reason", X.FIXTURES, ids=[f[0] for f in X.FIXTURES])
def test_fixture_reaches_its_named_outcome(name, factory, ok, reason):
    v = F.inspect(factory())
    assert (v.ok, v.reason) == (ok, reason), (name, v.detail)
    if ok: assert v.kind in ("pdf", "png", "jpeg", "csv") and v.mime
    else: assert v.reason in F.REASONS


def test_every_reason_has_an_actionable_message_and_none_echoes_content():
    used = {r for *_, r in X.FIXTURES if r}
    assert used <= set(F.REASONS)
    assert used | {"too_complex", "malware_detected"} == set(F.REASONS), "every reason the intake can give is exercised by a fixture or a later test"
    for code, msg in F.REASONS.items():
        assert msg.endswith(".") and 20 < len(msg) < 220 and "{" not in msg, code


def test_type_is_decided_by_content_not_by_name_or_declared_type():
    """inspect() is given bytes only: there is no parameter through which a filename or Content-Type could influence the decision."""
    import inspect as pyinspect
    assert list(pyinspect.signature(F.inspect).parameters) == ["data"]
    assert F.inspect(X.zip_bytes()).reason == "archive_refused"            # the same bytes are refused whatever they are called


def test_released_csv_has_every_formula_cell_neutralised_and_nothing_else_changed():
    data = dict((n, f) for n, f, *_ in X.FIXTURES)["csv_with_formula_cells"]()
    v = F.inspect(data)
    assert v.ok and v.formula_cells == 3
    out = list(csv.reader(io.StringIO(F.release(v, data).decode())))
    src = list(csv.reader(io.StringIO(data.decode())))
    assert [len(r) for r in out] == [len(r) for r in src]
    for a, b in zip(out, src):
        for x, y in zip(a, b): assert x == safe_intake_cell(y) and not x.startswith(("=", "+", "@"))


def test_pdf_png_jpeg_and_formula_free_csv_are_released_byte_for_byte():
    for f in (X.mini_pdf, X.png, X.jpeg, lambda: b"date,amount\n2025-04-07,-12.50\n"):
        d = f(); assert F.release(F.inspect(d), d) == d


def test_a_refused_file_cannot_be_released():
    with pytest.raises(ValueError): F.release(F.inspect(X.zip_bytes()), X.zip_bytes())


def test_the_object_stream_case_is_found_by_the_structural_walk_not_the_byte_scan():
    d = X.pdf_compressed_object_stream()
    assert b"JavaScript" not in d and b"/JS" not in d
    assert F.inspect(d).reason == "active_content"


def test_short_signatures_do_not_misread_a_csv():
    assert F.sniff(b"MZ Holdings,BMW\n1,2\n") is None and F.sniff(b"BMW,x\n") is None
    assert F.sniff(b"MZ\x90\x00" + b"\x00" * 60) == "executable" and F.sniff(b"BZh91AY&SY") == "archive"


@pytest.mark.parametrize("cell,kept", [("-12.50", True), ("+3", True), ("-1,234.56", True), ("1e5", True), ("0.5", True), ("-", False), ("+44 20 7946 0000", False),
                                       ("-2+3+cmd|' /C calc'!A0", False), ("=1+1", False), ("@SUM(A1)", False), ("-1,2,3", False), ("--1", False)])
def test_plain_numbers_in_a_client_csv_stay_numbers_and_formulas_do_not(cell, kept):
    assert (safe_intake_cell(cell) == cell) is kept, cell
