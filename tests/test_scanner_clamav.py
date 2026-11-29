"""Malware scanning against a real clamd with the real signature database (scripts/setup_clamav.sh). Part of: make test-scanner.
ClamAV unavailable is a failure here, not a skip."""
import datetime as dt
import pytest
import intake_fixtures as X
from clamav_support import Clamd
from intake.scanner import ClamdScanner, ScannerUnavailable


@pytest.fixture(scope="module")
def clamd():
    d = Clamd()
    yield d
    d.stop()


def test_the_eicar_test_file_is_detected(clamd):
    r = ClamdScanner(clamd.socket).scan(X.EICAR)
    assert r.verdict == "infected" and "Eicar" in r.signature and r.engine.startswith("ClamAV ")


@pytest.mark.parametrize("name", ["pdf_one_page", "png_photo", "jpeg_photo", "csv_bank_statement"])
def test_ordinary_documents_scan_clean(clamd, name):
    data = dict((n, f) for n, f, *_ in X.FIXTURES)[name]()
    assert ClamdScanner(clamd.socket).scan(data).verdict == "clean"


def test_the_signature_database_is_fresh_and_its_version_is_recorded(clamd):
    engine, built = ClamdScanner(clamd.socket).version()
    assert engine.count("/") == 1 and dt.datetime.now(dt.timezone.utc) - built < dt.timedelta(days=3)


def test_a_stopped_daemon_fails_closed():
    d = Clamd(); path = d.socket; d.stop()
    with pytest.raises(ScannerUnavailable) as e: ClamdScanner(path, timeout=2).scan(X.EICAR)
    assert e.value.kind == "no_daemon"
