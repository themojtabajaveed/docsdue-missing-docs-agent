"""Operator tool for extraction. Runs as the internal service role, signed as the system principal (R29: the human operator is not recorded).

  approve-config   register a pinned model config, approved on the evidence of ONE eval report (decision 4 of 12 Oct 2026): the report must be a
                   development-set (dev_v1) run, synthetic, not final, of exactly this provider and model, with THIS code's prompt hash and schema
                   version. --approved-by names who approved it (the founder's explicit approval naming the run). A report produced against a loopback
                   test server is refused unless --allow-test-endpoint (tests and demos only; the database refuses such a config on production).
  list-configs     every config, approved or retired, with its evidence
  retire-config    retire one (final; tenants' policies stop using it at once)
  health           the extraction queue: counts per state, the oldest due job, expired leases (no names, no content)"""
import argparse, hashlib, json, pathlib, sys, uuid
import psycopg2
from mdb.session import SYSTEM_PRINCIPAL, Identity, transaction
from . import prompt


class OpsError(Exception): pass


def check_report(path, provider: str, model: str) -> tuple[dict, str]:
    """Validate an eval report as evidence for a config. Returns (meta, sha256 of the file)."""
    p = pathlib.Path(path)
    if not p.is_file(): raise OpsError(f"no eval report at {path}")
    raw = p.read_bytes()
    try: rep = json.loads(raw)
    except ValueError: raise OpsError("the eval report is not JSON") from None
    m = rep.get("meta") or {}
    ds = m.get("dataset") or {}
    problems = []
    if m.get("evidence_kind") != "live": problems.append(f"evidence_kind is {m.get('evidence_kind')!r}, not a live run")
    if ds.get("split") != "dev" or ds.get("name") != "dev_v1": problems.append("the run is not on the development set dev_v1")
    if ds.get("synthetic") is not True: problems.append("the dataset is not marked synthetic")
    if m.get("final") is not False: problems.append("a final (held-out) run cannot approve a config")
    if (m.get("prompt") or {}).get("system_sha256") != prompt.PROMPT_SHA256: problems.append("the run used a different prompt than this code's")
    if m.get("schema_version") != prompt.SCHEMA_VERSION: problems.append(f"the run used schema version {m.get('schema_version')!r}, not {prompt.SCHEMA_VERSION}")
    if m.get("provider_name") != provider: problems.append(f"the run's provider is {m.get('provider_name')!r}, not {provider!r}")
    seen = m.get("model_ids")
    if seen != model: problems.append(f"the run's model ids are {seen!r}, not exactly {model!r}")
    if problems: raise OpsError("the eval report does not support this config: " + "; ".join(problems))
    return m, hashlib.sha256(raw).hexdigest()


def approve_config(svc_conn, *, provider, model, key_env, supports_pdf, supports_images, report_path, approved_by, allow_test_endpoint=False) -> dict:
    meta, sha = check_report(report_path, provider, model)
    test_ep = meta.get("endpoint") != "official"
    if test_ep and not allow_test_endpoint: raise OpsError("the eval ran against a test endpoint, not the provider; pass --allow-test-endpoint only for tests and demos")
    if not approved_by or not approved_by.strip(): raise OpsError("--approved-by is required (who approved this, naming the run)")
    with transaction(svc_conn, "mda_service", Identity(SYSTEM_PRINCIPAL), switch_role=False) as cur:
        cur.execute("""INSERT INTO mda.model_configs (provider, model_id, key_env, supports_pdf, supports_images, prompt_version, prompt_sha256, schema_version, purpose,
                           eval_run_id, eval_report_sha256, test_endpoint, approved_by) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, 'synthetic', %s, %s, %s, %s) RETURNING id""",
                    (provider, model, key_env, supports_pdf, supports_images, prompt.PROMPT_VERSION, prompt.PROMPT_SHA256, prompt.SCHEMA_VERSION,
                     meta["run_id"], sha, test_ep, approved_by.strip()))
        cid = cur.fetchone()[0]
    return {"config_id": str(cid), "provider": provider, "model_id": model, "eval_run_id": meta["run_id"], "eval_report_sha256": sha, "test_endpoint": test_ep,
            "purpose": "synthetic", "prompt_version": prompt.PROMPT_VERSION}


def list_configs(svc_conn) -> list[dict]:
    with transaction(svc_conn, "mda_service", Identity(SYSTEM_PRINCIPAL), switch_role=False) as cur:
        cur.execute("""SELECT id, provider, model_id, key_env, prompt_version, schema_version, purpose, status, eval_run_id, test_endpoint, approved_by, created_at, retired_at
                       FROM mda.model_configs ORDER BY created_at""")
        cols = [d.name for d in cur.description]
        return [dict(zip(cols, r)) for r in cur.fetchall()]


def retire_config(svc_conn, config_id: uuid.UUID) -> dict:
    with transaction(svc_conn, "mda_service", Identity(SYSTEM_PRINCIPAL), switch_role=False) as cur:
        cur.execute("UPDATE mda.model_configs SET status = 'retired' WHERE id = %s AND status = 'approved' RETURNING id", (str(config_id),))
        if cur.fetchone() is None: raise OpsError("no approved config with that id")
    return {"config_id": str(config_id), "status": "retired"}


def health(svc_conn) -> list[dict]:
    with transaction(svc_conn, "mda_service", Identity(SYSTEM_PRINCIPAL), switch_role=False) as cur:
        cur.execute("SELECT state, jobs, oldest_run_after, expired_leases FROM mda.extraction_queue_health()")
        return [{"state": r[0], "jobs": r[1], "oldest_run_after": r[2].isoformat() if r[2] else None, "expired_leases": r[3]} for r in cur.fetchall()]


def main(argv=None) -> int:
    from mdb.conn import ConfigError, service_connection_from_env
    ap = argparse.ArgumentParser(prog="extraction.ops", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    a_ = sub.add_parser("approve-config")
    a_.add_argument("--provider", required=True, choices=["gemini", "groq", "openai"]); a_.add_argument("--model", required=True)
    a_.add_argument("--key-env", required=True); a_.add_argument("--pdf", action="store_true"); a_.add_argument("--images", action="store_true")
    a_.add_argument("--eval-report", required=True); a_.add_argument("--approved-by", required=True); a_.add_argument("--allow-test-endpoint", action="store_true")
    sub.add_parser("list-configs")
    r = sub.add_parser("retire-config"); r.add_argument("--id", required=True)
    sub.add_parser("health")
    a = ap.parse_args(argv)
    try: conn = service_connection_from_env()
    except (ConfigError, psycopg2.Error) as e:
        print(f"REFUSED: {e if isinstance(e, ConfigError) else type(e).__name__}", file=sys.stderr); return 2
    try:
        if a.cmd == "approve-config":
            out = approve_config(conn, provider=a.provider, model=a.model, key_env=a.key_env, supports_pdf=a.pdf, supports_images=a.images,
                                 report_path=a.eval_report, approved_by=a.approved_by, allow_test_endpoint=a.allow_test_endpoint)
        elif a.cmd == "list-configs": out = list_configs(conn)
        elif a.cmd == "retire-config":
            try: cid = uuid.UUID(a.id)
            except ValueError: raise OpsError("--id must be a UUID")
            out = retire_config(conn, cid)
        else: out = health(conn)
    except OpsError as e:
        print(f"REFUSED: {e}", file=sys.stderr); return 1
    except psycopg2.Error as e:
        print(f"REFUSED: the database refused it ({e.pgcode}: {(e.diag.message_primary or '')[:160]})", file=sys.stderr); return 1
    finally: conn.close()
    print(json.dumps(out, indent=1, default=str))
    return 0


if __name__ == "__main__":
    sys.exit(main())
