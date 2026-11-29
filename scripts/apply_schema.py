"""Apply db_schema.sql to the Supabase Postgres database. Safe to re-run.
Needs the direct/pooler connection string from Supabase: Project Settings > Database > Connection string (URI), with your DB password filled in.
  export SUPABASE_DB_URL='postgresql://postgres.<ref>:<DB_PASSWORD>@<host>:5432/postgres'
  python scripts/apply_schema.py            # applies
  python scripts/apply_schema.py --check    # lists the tables that exist, changes nothing
The password never goes in the repo or in chat."""
import os, sys, pathlib
import psycopg2
url = os.environ.get("SUPABASE_DB_URL") or sys.exit("SUPABASE_DB_URL is not set (see the docstring)")
sql = (pathlib.Path(__file__).resolve().parent.parent / "db_schema.sql").read_text()
conn = psycopg2.connect(url, connect_timeout=15)
try:
    with conn, conn.cursor() as cur:
        if "--check" not in sys.argv: cur.execute(sql); print("schema applied")
        cur.execute("select table_name, (select relrowsecurity from pg_class where relname = table_name and relkind = 'r') as rls from information_schema.tables where table_schema='public' and table_name in ('clients','documents','extractions','checklist_results','chases','audit_log') order by 1")
        for t, rls in cur.fetchall(): print(f"  {t:20} RLS {'on' if rls else 'OFF'}")
finally: conn.close()
