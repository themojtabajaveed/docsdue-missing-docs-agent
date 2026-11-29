"""Operator commands for requirement templates. Connects as the internal service and signs as the system principal (MDA_DB_HOST / MDA_DB_NAME /
MDA_SERVICE_PASSWORD).

  python -m requirements.ops publish-builtins   publish each built-in template (src/requirements/templates/*.yaml) as a new version if it changed
  python -m requirements.ops check-builtins     validate the built-in templates without a database (exit 1 on any problem)"""
import json, sys
from mdb.session import Identity, SYSTEM_PRINCIPAL, transaction
from . import store, template


def main(argv=None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    if argv == ["check-builtins"]:
        probs = []
        for p in sorted(template.BUILTIN_DIR.glob("*.yaml")):
            try: t = template.load_yaml(p.read_text()); print(f"{p.name}: ok, {len(t.items)} items, sha256 {t.sha256[:16]}")
            except template.TemplateError as e: probs.append(f"{p.name}: {e}")
        for x in probs: print(x, file=sys.stderr)
        return 1 if probs else 0
    if argv != ["publish-builtins"]: print(__doc__, file=sys.stderr); return 2
    from mdb.conn import ConfigError, service_connection_from_env
    try: conn = service_connection_from_env()
    except ConfigError as e: print(f"REFUSED: {e}", file=sys.stderr); return 2
    try:
        with transaction(conn, "mda_service", Identity(SYSTEM_PRINCIPAL), switch_role=False) as cur:
            print(json.dumps(store.publish_builtins(cur), indent=1))
    finally: conn.close()
    return 0


if __name__ == "__main__": sys.exit(main())
