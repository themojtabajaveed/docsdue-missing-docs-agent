"""Shared M2 test support: a real PostgreSQL cluster, databases cloned from a migrated+seeded template, token minting and API clients."""
import base64, dataclasses, datetime as dt, json, pathlib, shutil, sys, uuid
ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
import jwt
import psycopg2
from cryptography.hazmat.primitives.asymmetric import ec, rsa
from cryptography.hazmat.primitives import serialization
from psycopg2 import sql
from fastapi.testclient import TestClient
from mdb import migrate, roles, seed as seedmod, session
from mdb.pgharness import Cluster
from mdb.store import LocalObjectStore
from api.app import create_app
from api.auth import StaticJwks, TokenVerifier
from api.config import Settings
from api.db import Database
from intake.quarantine import QuarantineWriter
from intake.scanner import ScanResult, ScannerUnavailable
from intake.worker import Worker

ISS, AUD = "https://idp.example.test/", "missing-docs-api"
UTC = dt.timezone.utc


def _b64(i: int, size: int | None = None) -> str:
    """base64url of a big-endian integer; `size` fixes the byte length (EC coordinates are always 32 bytes for P-256, RFC 7518 6.2.1.2)."""
    return base64.urlsafe_b64encode(i.to_bytes(size or (i.bit_length() + 7) // 8, "big")).rstrip(b"=").decode()


class Keys:
    """An RSA and an EC signing key; `jwks()` is what the API is configured with. `mint` signs a token like an identity provider would."""
    def __init__(self):
        self.rsa = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        self.ec = ec.generate_private_key(ec.SECP256R1())
        self.other = rsa.generate_private_key(public_exponent=65537, key_size=2048)       # a key the API does not trust

    def jwks(self) -> dict:
        n = self.rsa.public_key().public_numbers(); e = self.ec.public_key().public_numbers()
        return {"keys": [{"kty": "RSA", "kid": "rsa1", "alg": "RS256", "use": "sig", "n": _b64(n.n), "e": _b64(n.e)},
                         {"kty": "EC", "kid": "ec1", "alg": "ES256", "use": "sig", "crv": "P-256", "x": _b64(e.x, 32), "y": _b64(e.y, 32)}]}

    def mint(self, sub, *, mfa=True, iat=None, ttl=3600, iss=ISS, aud=AUD, kid="rsa1", alg="RS256", key=None, extra=None, drop=()):
        now = iat or dt.datetime.now(UTC) - dt.timedelta(seconds=1)
        claims = {"iss": iss, "aud": aud, "sub": str(sub), "iat": int(now.timestamp()), "exp": int(now.timestamp()) + ttl, "amr": ["pwd", "mfa"] if mfa else ["pwd"], "jti": uuid.uuid4().hex}
        claims.update(extra or {})
        for k in drop: claims.pop(k, None)
        k = key or (self.ec if alg == "ES256" else self.rsa)
        return jwt.encode(claims, k, algorithm=alg, headers={"kid": kid})


KEYS = Keys()


@dataclasses.dataclass
class Env:
    cluster: Cluster
    dbname: str
    store_dir: pathlib.Path
    _dbs: list = dataclasses.field(default_factory=list)

    def close(self):
        """Close every API connection pool this environment opened (a pool keeps its connections until closed)."""
        while self._dbs:
            try: self._dbs.pop().close()
            except Exception: pass

    def conn(self, role="mda_authenticator"):
        return self.cluster.connect(self.dbname, role, self.cluster.passwords[role])

    def admin(self): return self.cluster.connect(self.dbname)

    @property
    def quarantine_dir(self) -> pathlib.Path: return self.store_dir.parent / (self.store_dir.name + "_quarantine")

    def quarantine(self) -> LocalObjectStore: return LocalObjectStore(self.quarantine_dir)

    def worker(self, scanner=None, **kw) -> Worker:
        """The real intake worker against this database, with a scriptable scanner (the real ClamAV is exercised in test_scanner_clamav.py)."""
        return Worker(lambda: self.conn("mda_service"), self.quarantine(), LocalObjectStore(self.store_dir), scanner or FakeScanner(), **kw)

    def extraction_worker(self, provider_url=None, keys=None, **kw):
        """The real extraction worker against this database and store; provider_url points every provider at a loopback fake (tests/fake_provider.py)."""
        from extraction.worker import Worker as XWorker
        env = {**(keys if keys is not None else {"GEMINI_API_KEY": "test-gemini-key-not-real"}),
               **({f"MDA_PROVIDER_URL_{p}": provider_url for p in ("GEMINI", "GROQ", "OPENAI")} if provider_url else {})}
        kw.setdefault("sleep", lambda s: None)
        return XWorker(lambda: self.conn("mda_service"), LocalObjectStore(self.store_dir), env=env, **kw)

    def drain_extraction(self, provider_url=None, **kw) -> list[str]:
        w, out = self.extraction_worker(provider_url, **kw), []
        try:
            while (o := w.run_once()) is not None: out.append(o)
        finally: w.close()
        return out

    def drain(self, scanner=None, **kw) -> list[str]:
        """Run the worker until no job is due; return the outcomes in order."""
        w, out = self.worker(scanner, **kw), []
        try:
            while (o := w.run_once()) is not None: out.append(o)
        finally: w.close()
        return out

    def settings(self, **over) -> Settings:
        base = dict(db_host=str(self.cluster.sock), db_port=self.cluster.port, db_name=self.dbname, db_user="mda_authenticator",
                    db_password=self.cluster.passwords["mda_authenticator"], db_sslmode="disable", jwt_issuer=ISS, jwt_audience=AUD,
                    jwks_file=None, jwks_url=None, store_dir=str(self.store_dir), quarantine_dir=str(self.quarantine_dir))
        base.update(over)
        return Settings(**base)

    def app(self, keys=KEYS, **over):
        s = self.settings(**over)
        db = Database(s); self._dbs.append(db)
        a = create_app(s, TokenVerifier(StaticJwks(keys.jwks()), ISS, AUD), db, LocalObjectStore(self.store_dir), QuarantineWriter(self.quarantine()))
        a.state.db = db
        return a

    def client(self, **over) -> TestClient:
        return TestClient(self.app(**over), raise_server_exceptions=False)


class FakeScanner:
    """Clean unless told otherwise: `infected` holds byte strings to flag, `down` makes every scan fail closed (ScannerUnavailable)."""
    def __init__(self, infected=(), down=False):
        self.infected, self.down, self.calls = set(infected), down, 0

    def scan(self, data):
        self.calls += 1
        if self.down: raise ScannerUnavailable("no_daemon", "fake scanner switched off")
        if data in self.infected: return ScanResult("infected", "FakeAV 1/1", "Fake.Test-Signature")
        return ScanResult("clean", "FakeAV 1/1")


def new_cluster() -> Cluster:
    c = Cluster().init().start()
    c.new_passwords()
    return c


def build_database(c: Cluster, name: str, store_dir: pathlib.Path, environment="demo", do_seed=True, seed_jobs=True) -> Env:
    c.create_database(name)
    admin = c.connect(name)
    try:
        roles.provision(admin, name, c.passwords)
        migrate.Migrator(admin).up()
        with admin.cursor() as cur:
            cur.execute("SET ROLE mda_owner")
            cur.execute("SELECT mda.declare_environment(%s)", (environment,))
        admin.commit()
    finally: admin.close()
    env = Env(c, name, store_dir)
    if do_seed:
        svc = env.conn("mda_service")
        try: seedmod.seed(svc, LocalObjectStore(store_dir), environment, with_jobs=seed_jobs)
        finally: svc.close()
    return env


def clone_database(c: Cluster, template: Env, name: str, store_dir: pathlib.Path) -> Env:
    admin = c.connect()
    admin.autocommit = True
    with admin.cursor() as cur:
        cur.execute(sql.SQL("CREATE DATABASE {} TEMPLATE {}").format(sql.Identifier(name), sql.Identifier(template.dbname)))
    admin.close()
    a = c.connect(name)                              # database ACLs are not copied from a template: re-run the (idempotent) provisioning for this database
    try: roles.provision(a, name, c.passwords)
    finally: a.close()
    shutil.copytree(template.store_dir, store_dir)
    return Env(c, name, store_dir)


def bearer(sub, **kw): return {"Authorization": "Bearer " + KEYS.mint(sub, **kw)}


T = seedmod.tenant_id
U = seedmod.user_id
