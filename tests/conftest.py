"""Fixtures for the PostgreSQL-backed tests (M2). The cluster starts lazily, only when a test asks for it, and is destroyed at the end of the session."""
import itertools, pathlib, shutil, sys, tempfile
import pytest
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
sys.path.insert(1, str(pathlib.Path(__file__).resolve().parents[1] / "src"))


@pytest.fixture(scope="session")
def cluster():
    import mda_support as M
    c = M.new_cluster()
    yield c
    c.destroy()


@pytest.fixture(scope="session")
def workdir():
    d = pathlib.Path(tempfile.mkdtemp(prefix="mdawork-"))
    yield d
    shutil.rmtree(d, ignore_errors=True)


@pytest.fixture(scope="session")
def template(cluster, workdir):
    """A migrated + seeded demo database that is cloned (not rebuilt) for every test that wants a private copy."""
    import mda_support as M
    return M.build_database(cluster, "tpl_seeded", workdir / "store_tpl")


@pytest.fixture
def env(cluster, template, workdir):
    """A private, seeded database per test, so tests that revoke users or write rows cannot affect each other."""
    import mda_support as M
    n = next(_counter)
    e = M.clone_database(cluster, template, f"t{n}", workdir / f"store_{n}")
    yield e
    e.close()


_counter = itertools.count(1)
