"""Two independent, fully fictional practices for isolation testing and demos. Deterministic UUIDs (uuid5) make the seed idempotent.
Runs as the internal service role, signing every write as the system principal. Refuses unless the deployment is a demo or staging
environment (the database independently refuses synthetic tenants in production). Emails use the reserved .test domain; no real person or firm is represented."""
import dataclasses, hashlib, uuid
from .session import Identity, SYSTEM_PRINCIPAL, transaction
from .store import StoreError, object_key

NS = uuid.UUID("5d0a6f2e-3a5b-4c53-9b5d-2f0d5a1e7c11")


def sid(*parts) -> uuid.UUID: return uuid.uuid5(NS, "/".join(parts))


@dataclasses.dataclass(frozen=True)
class Practice:
    key: str
    name: str
    slug: str


PRACTICES = (Practice("alder", "Alder Row Accountancy (SYNTHETIC)", "alder-row"), Practice("brindle", "Brindle Quay Partners (SYNTHETIC)", "brindle-quay"))
ROLE_USERS = (("admin", "admin"), ("reviewer", "reviewer"), ("readonly", "read_only"), ("revoked", "reviewer"))
CLIENTS = (("Fenwick Bakery Ltd", "FB01"), ("Marlow Plumbing Services", "MP02"), ("Quill & Co Design", "QC03"))


def tenant_id(p): return sid("tenant", p)
def user_id(p, who): return sid("user", p, who)
MULTI_USER = sid("user", "multi")          # reviewer in alder, read-only in brindle: the user used to test tenant switching
def client_id(p, ref): return sid("client", p, ref)
def job_id(p, ref, n): return sid("job", p, ref, str(n))
def object_id(p): return sid("object", p)


SAMPLE_BYTES = {p.key: f"SYNTHETIC receipt for {p.name}\nTotal: 12.50 GBP\n".encode() for p in PRACTICES}


def seed(svc_conn, store, environment: str, with_jobs: bool = True) -> dict:
    """with_jobs=False seeds the practices, people and clients but not the year-end jobs or the sample object (used only by the dense demo,
    scripts/demo.py --dense, so its queue shows exactly the jobs it builds). Every test seeds the jobs."""
    if environment not in ("demo", "staging"): raise RuntimeError(f"refusing to seed synthetic practices into a {environment!r} deployment")
    out = {"tenants": 0, "users": 0, "memberships": 0, "clients": 0, "jobs": 0, "objects": 0}
    S = SYSTEM_PRINCIPAL
    with transaction(svc_conn, "mda_service", Identity(S), switch_role=False) as cur:
        cur.execute("SELECT environment FROM mda.deployment")
        row = cur.fetchone()
        if not row or row[0] != environment: raise RuntimeError(f"database environment is {row and row[0]!r}, expected {environment!r}")
        cur.execute("INSERT INTO mda.users (id, kind, email, display_name) VALUES (%s, 'staff', %s, %s) ON CONFLICT (id) DO NOTHING",
                    (str(MULTI_USER), "multi@seed.example.test", "Morgan Multi (SYNTHETIC)"))
        out["users"] += cur.rowcount
    for p in PRACTICES:
        T = tenant_id(p.key)
        with transaction(svc_conn, "mda_service", Identity(S, T), switch_role=False) as cur:
            cur.execute("INSERT INTO mda.tenants (id, name, slug, is_synthetic) VALUES (%s, %s, %s, true) ON CONFLICT (id) DO NOTHING", (str(T), p.name, p.slug))
            out["tenants"] += cur.rowcount
            for who, role in ROLE_USERS:
                U = user_id(p.key, who)
                cur.execute("INSERT INTO mda.users (id, kind, email, display_name) VALUES (%s, 'staff', %s, %s) ON CONFLICT (id) DO NOTHING",
                            (str(U), f"{who}@{p.slug}.example.test", f"{who.title()} {p.key.title()} (SYNTHETIC)"))
                out["users"] += cur.rowcount
                cur.execute("""INSERT INTO mda.memberships (tenant_id, user_id, role) SELECT %s, %s, %s
                               WHERE NOT EXISTS (SELECT 1 FROM mda.memberships WHERE tenant_id = %s AND user_id = %s)""", (str(T), str(U), role, str(T), str(U)))
                out["memberships"] += cur.rowcount
                if who == "revoked":
                    cur.execute("UPDATE mda.memberships SET revoked_at = now() WHERE tenant_id = %s AND user_id = %s AND revoked_at IS NULL", (str(T), str(U)))
            cur.execute("""INSERT INTO mda.memberships (tenant_id, user_id, role) SELECT %s, %s, %s
                           WHERE NOT EXISTS (SELECT 1 FROM mda.memberships WHERE tenant_id = %s AND user_id = %s)""",
                        (str(T), str(MULTI_USER), "reviewer" if p.key == "alder" else "read_only", str(T), str(MULTI_USER)))
            out["memberships"] += cur.rowcount
            for name, ref in CLIENTS:
                cur.execute("INSERT INTO mda.clients (id, tenant_id, name, reference) VALUES (%s, %s, %s, %s) ON CONFLICT (id) DO NOTHING",
                            (str(client_id(p.key, ref)), str(T), f"{name} [{p.key}]", ref))
                out["clients"] += cur.rowcount
                for n in ((1, 2) if with_jobs else ()):
                    cur.execute("INSERT INTO mda.jobs (id, tenant_id, client_id, title, period_start, period_end, status) VALUES (%s, %s, %s, %s, %s, %s, 'open') ON CONFLICT (id) DO NOTHING",
                                (str(job_id(p.key, ref, n)), str(T), str(client_id(p.key, ref)), f"Year end {2024 + n} - {ref}", f"{2024 + n - 1}-04-06", f"{2024 + n}-04-05"))
                    out["jobs"] += cur.rowcount
            if not with_jobs: continue
            data, O = SAMPLE_BYTES[p.key], object_id(p.key)
            cur.execute("""INSERT INTO mda.storage_objects (id, tenant_id, job_id, object_key, filename, content_type, size_bytes, sha256)
                           VALUES (%s, %s, %s, %s, 'receipt-synthetic.txt', 'text/plain', %s, %s) ON CONFLICT (id) DO NOTHING""",
                        (str(O), str(T), str(job_id(p.key, CLIENTS[0][1], 1)), object_key(T, O), len(data), hashlib.sha256(data).hexdigest()))
            if cur.rowcount:
                out["objects"] += 1
                try: store.put(T, O, data)
                except StoreError:                       # a rolled-back-and-restored database may still have the file: accept it only if the bytes are identical
                    if store.get(T, O) != data: raise
    return out


def main(argv=None) -> int:
    """python -m mdb.seed --environment demo --store-dir DIR   (connects as mda_service: MDA_DB_HOST/PORT/NAME, MDA_SERVICE_PASSWORD)"""
    import argparse, os, sys
    import psycopg2
    from .store import LocalObjectStore
    ap = argparse.ArgumentParser(prog="mdb.seed", description=main.__doc__)
    ap.add_argument("--environment", required=True, choices=["demo", "staging"])
    ap.add_argument("--store-dir", required=True)
    a = ap.parse_args(argv)
    try:
        host, name, pw = os.environ["MDA_DB_HOST"], os.environ["MDA_DB_NAME"], os.environ["MDA_SERVICE_PASSWORD"]
    except KeyError as e:
        print(f"REFUSED: environment variable {e.args[0]} is not set", file=sys.stderr); return 2
    kw = dict(host=host, port=int(os.environ.get("MDA_DB_PORT", "5432")), dbname=name, user="mda_service", password=pw, connect_timeout=10)
    if not host.startswith("/"): kw["sslmode"] = os.environ.get("MDA_DB_SSLMODE", "verify-full")
    conn = psycopg2.connect(**kw)
    try: print(seed(conn, LocalObjectStore(a.store_dir), a.environment))
    except (RuntimeError, psycopg2.Error) as e:
        print(f"FAILED: {type(e).__name__}: {str(e).strip()[:300]}", file=sys.stderr); return 1
    finally: conn.close()
    return 0


if __name__ == "__main__":
    import sys
    sys.exit(main())
