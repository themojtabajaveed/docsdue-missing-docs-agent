"""M2 persistence layer: ephemeral Postgres harness, role provisioning, migration runner and seeds.
Postgres is the only datastore here and no vendor service is assumed (ADR-007)."""
import pathlib
SRC = pathlib.Path(__file__).resolve().parents[1]
ROOT = SRC.parent
MIGRATIONS_DIR = ROOT / "db" / "migrations"
