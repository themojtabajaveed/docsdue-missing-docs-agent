"""Plain-SQL migration runner. No framework: NNNN_name.up.sql / NNNN_name.down.sql pairs in db/migrations.

Guarantees (each one has a test in tests/test_migrations.py):
  * each migration runs in its own transaction together with its bookkeeping row: a failing statement leaves nothing behind
  * an advisory lock serialises concurrent runners
  * applied migrations are verified against their recorded checksums: an edited-after-applying file is refused (drift)
  * the database may not be ahead of the code, files may not have gaps, every up has a down
  * DOWN is destructive: it needs confirm=True and is refused on a production deployment (recover by restoring a backup)
Everything runs as mda_owner (SET ROLE), so objects are owned by the migration owner and never by the connecting superuser."""
import dataclasses, hashlib, pathlib, re, sys
import psycopg2, psycopg2.extensions
from psycopg2 import sql
from . import MIGRATIONS_DIR

LOCK_KEY = 7_204_1999      # arbitrary constant: pg_advisory_lock(LOCK_KEY)
OWNER_ROLE = "mda_owner"
NAME_RE = re.compile(r"^(\d{4})_([a-z0-9_]+)\.(up|down)\.sql$")


class MigrationError(RuntimeError): pass


@dataclasses.dataclass(frozen=True)
class Migration:
    version: int
    name: str
    up: str
    down: str
    up_sha: str
    down_sha: str


def _sha(t: str) -> str: return hashlib.sha256(t.encode("utf-8")).hexdigest()


def load_migrations(directory=MIGRATIONS_DIR) -> list[Migration]:
    d = pathlib.Path(directory)
    if not d.is_dir(): raise MigrationError(f"migrations directory {d} does not exist")
    found: dict[int, dict] = {}
    for f in sorted(d.iterdir()):
        if f.name.startswith(".") or f.is_dir(): continue
        m = NAME_RE.match(f.name)
        if not m: raise MigrationError(f"unexpected file in migrations directory: {f.name} (expected NNNN_name.up.sql / .down.sql)")
        v, name, direction = int(m[1]), m[2], m[3]
        e = found.setdefault(v, {"name": name})
        if e["name"] != name: raise MigrationError(f"version {v:04d} has two different names: {e['name']} and {name}")
        text = f.read_text(encoding="utf-8")
        if not text.strip(): raise MigrationError(f"{f.name} is empty")
        e[direction] = text
    out = []
    for v in sorted(found):
        e = found[v]
        for k in ("up", "down"):
            if k not in e: raise MigrationError(f"migration {v:04d}_{e['name']} has no .{k}.sql")
        out.append(Migration(v, e["name"], e["up"], e["down"], _sha(e["up"]), _sha(e["down"])))
    if [m.version for m in out] != list(range(1, len(out) + 1)):
        raise MigrationError(f"migration versions must be contiguous from 0001, found {[m.version for m in out]}")
    return out


class Migrator:
    def __init__(self, conn, directory=MIGRATIONS_DIR, owner_role=OWNER_ROLE):
        self.conn, self.migrations, self.owner = conn, load_migrations(directory), owner_role
        self.log = lambda msg: print(msg, file=sys.stderr)

    # -- bookkeeping -----------------------------------------------------------------------------------------------------
    def _begin(self, cur):
        cur.execute("SELECT pg_advisory_xact_lock(%s)", (LOCK_KEY,))
        cur.execute(sql.SQL("SET LOCAL ROLE {}").format(sql.Identifier(self.owner)))
        cur.execute(sql.SQL("CREATE SCHEMA IF NOT EXISTS mda_migrations AUTHORIZATION {}").format(sql.Identifier(self.owner)))
        cur.execute("""CREATE TABLE IF NOT EXISTS mda_migrations.applied (
            version int PRIMARY KEY, name text NOT NULL, up_sha256 text NOT NULL, down_sha256 text NOT NULL,
            applied_at timestamptz NOT NULL DEFAULT now(), applied_by text NOT NULL DEFAULT session_user)""")

    def applied(self, cur) -> list[tuple]:
        cur.execute("SELECT version, name, up_sha256, down_sha256 FROM mda_migrations.applied ORDER BY version")
        return cur.fetchall()

    def _check_state(self, cur):
        have = self.applied(cur)
        by_v = {m.version: m for m in self.migrations}
        for i, (v, name, up, down) in enumerate(have):
            if v != i + 1: raise MigrationError(f"applied migrations are not contiguous (found version {v} at position {i + 1})")
            m = by_v.get(v)
            if m is None: raise MigrationError(f"database has migration {v:04d}_{name} that this code does not know: database is ahead of the code")
            if m.name != name: raise MigrationError(f"migration {v:04d} was applied as '{name}' but the file is now '{m.name}'")
            if m.up_sha != up: raise MigrationError(f"DRIFT: {v:04d}_{name}.up.sql was edited after it was applied (checksum mismatch); write a new migration instead")
            if m.down_sha != down: raise MigrationError(f"DRIFT: {v:04d}_{name}.down.sql was edited after the migration was applied (checksum mismatch)")
        return have

    def _run(self, work):
        if self.conn.info.transaction_status != psycopg2.extensions.TRANSACTION_STATUS_IDLE:
            raise MigrationError("the connection has an open transaction; the runner needs a clean connection (commit or roll back first)")
        try:
            self.conn.autocommit = False
            with self.conn.cursor() as cur:
                self._begin(cur)
                result = work(cur)
            self.conn.commit()
            return result
        except Exception:
            self.conn.rollback()
            raise

    # -- commands --------------------------------------------------------------------------------------------------------
    def status(self) -> dict:
        def work(cur):
            have = self._check_state(cur)
            return {"applied": [h[0] for h in have], "pending": [m.version for m in self.migrations[len(have):]], "latest": self.migrations[-1].version if self.migrations else 0}
        return self._run(work)

    def up(self, to: int | None = None) -> list[int]:
        target = self.migrations[-1].version if to is None else to
        if not 0 <= target <= len(self.migrations): raise MigrationError(f"no such migration version {target}")
        done: list[int] = []
        while True:
            def step(cur):
                have = self._check_state(cur)
                if len(have) >= target: return None
                m = self.migrations[len(have)]
                self.log(f"applying {m.version:04d}_{m.name}")
                cur.execute(m.up)
                cur.execute("INSERT INTO mda_migrations.applied (version, name, up_sha256, down_sha256) VALUES (%s, %s, %s, %s)", (m.version, m.name, m.up_sha, m.down_sha))
                return m.version
            v = self._run(step)
            if v is None: return done
            done.append(v)

    def down(self, to: int, confirm: bool = False) -> list[int]:
        """Roll back until only versions <= `to` remain. Destroys the data in the tables those migrations created."""
        if not confirm: raise MigrationError("DOWN is destructive: pass confirm=True (CLI: --confirm-destroy)")
        done: list[int] = []
        while True:
            def step(cur):
                have = self._check_state(cur)
                if len(have) <= to: return None
                if self._declared_production(cur): raise MigrationError("refusing to roll back a production deployment: restore a backup instead")
                m = self.migrations[len(have) - 1]
                self.log(f"rolling back {m.version:04d}_{m.name}")
                cur.execute(m.down)
                cur.execute("DELETE FROM mda_migrations.applied WHERE version = %s", (m.version,))
                return m.version
            v = self._run(step)
            if v is None: return done
            done.append(v)

    def declare_environment(self, env: str) -> None:
        """One-time, irreversible: records whether this database is a demo, staging or production deployment."""
        if env not in ("demo", "staging", "production"): raise MigrationError("environment must be demo, staging or production")
        def work(cur):
            cur.execute("SELECT to_regclass('mda.deployment') IS NOT NULL")
            if not cur.fetchone()[0]: raise MigrationError("run migrations before declaring the environment")
            cur.execute("SELECT environment FROM mda.deployment")
            row = cur.fetchone()
            if row: raise MigrationError(f"this database is already declared as {row[0]!r}; the declaration cannot be changed")
            cur.execute("SELECT mda.declare_environment(%s)", (env,))
        self._run(work)

    def _declared_production(self, cur) -> bool:
        cur.execute("SELECT to_regclass('mda.deployment') IS NOT NULL")
        if not cur.fetchone()[0]: return False
        cur.execute("SELECT exists(SELECT 1 FROM mda.deployment WHERE environment = 'production')")      # mda_owner has a read policy on this one table
        return cur.fetchone()[0]


def main(argv=None) -> int:
    """python -m mdb.migrate status | up [--to N] | down --to N --confirm-destroy | declare-environment demo|staging|production   (connection: MDA_DB_HOST/PORT/NAME, MDA_ADMIN_USER/PASSWORD)"""
    import argparse
    from .conn import admin_connection_from_env
    ap = argparse.ArgumentParser(prog="mdb.migrate", description=main.__doc__)
    ap.add_argument("command", choices=["status", "up", "down", "declare-environment"])
    ap.add_argument("environment", nargs="?")
    ap.add_argument("--to", type=int)
    ap.add_argument("--dir", default=str(MIGRATIONS_DIR))
    ap.add_argument("--confirm-destroy", action="store_true")
    a = ap.parse_args(argv)
    conn, _ = admin_connection_from_env()
    try:
        mg = Migrator(conn, a.dir)
        if a.command == "status": print(mg.status())
        elif a.command == "up": print({"applied_now": mg.up(a.to)})
        elif a.command == "declare-environment":
            if not a.environment: raise MigrationError("declare-environment needs demo, staging or production")
            mg.declare_environment(a.environment); print({"environment": a.environment})
        else:
            if a.to is None: raise MigrationError("down needs --to N (the version to keep)")
            print({"rolled_back": mg.down(a.to, a.confirm_destroy)})
    except (MigrationError, psycopg2.Error) as e:
        print(f"FAILED: {type(e).__name__}: {str(e).strip()[:500]}", file=sys.stderr); return 1
    finally: conn.close()
    return 0


if __name__ == "__main__": sys.exit(main())
