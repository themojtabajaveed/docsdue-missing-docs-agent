"""Static and hygiene guards. Part of: make test-isolation
 * no SQL is ever assembled from variable text in src/api, src/mdb or src/intake (the database trusts identity set by the API, so injection must be impossible)
 * the service/owner database credentials are unreachable from the API code, the dashboard and any browser-deliverable asset
 * API responses, logs and settings never contain secrets, tokens, SQL or file-system paths."""
import ast, pathlib, re, subprocess
import pytest
import mda_support as M
from mdb import seed
from test_isolation import TA, TB, A_CLIENT, A_JOB, A_OBJ

ROOT = M.ROOT
SCOPES = ("src/api", "src/mdb", "src/intake")
EXEC_NAMES = {"execute", "executemany", "mogrify", "copy_expert"}
# Executing the CONTENT of a migration file is the one place a non-literal reaches execute(); the files are version-controlled and checksum-verified.
ALLOWED_EXEC = {("src/mdb/migrate.py", "m.up"), ("src/mdb/migrate.py", "m.down"),
                ("src/mdb/pgharness.py", "sql")}      # test-harness helper admin_scalar(): only ever called with literals from tests
SAFE_SQL_ROOTS = {"SQL", "Identifier", "Literal", "Composed", "Placeholder"}


def _root_name(node):
    while True:
        if isinstance(node, ast.Call): node = node.func
        elif isinstance(node, ast.Attribute): node = node.value
        else: break
    return node.id if isinstance(node, ast.Name) else None


def _const_expr(n) -> bool:
    """A compile-time constant: string literal, UPPERCASE module constant, concatenation/conditional of those."""
    if isinstance(n, ast.Constant): return isinstance(n.value, str)
    if isinstance(n, ast.Name): return n.id.isupper()
    if isinstance(n, ast.BinOp) and isinstance(n.op, ast.Add): return _const_expr(n.left) and _const_expr(n.right)
    if isinstance(n, ast.IfExp): return _const_expr(n.body) and _const_expr(n.orelse)
    if isinstance(n, ast.JoinedStr): return all(isinstance(v, ast.Constant) or (isinstance(v, ast.FormattedValue) and _const_expr(v.value) and v.format_spec is None) for v in n.values)
    return False


def _safe(n, assigns, seen=frozenset()) -> bool:
    if _const_expr(n): return True
    if isinstance(n, ast.Name):
        if n.id in seen: return True            # self-reference (q = q + ...): the other assignments are checked on their own
        return n.id in assigns and all(_safe(v, assigns, seen | {n.id}) for v in assigns[n.id])
    if isinstance(n, ast.BinOp) and isinstance(n.op, ast.Add): return _safe(n.left, assigns, seen) and _safe(n.right, assigns, seen)
    if isinstance(n, ast.Call):
        root = None; f = n
        # sql.SQL("...").format(...) / sql.Identifier(x) chains: rooted in psycopg2.sql and the SQL text itself constant
        node = n
        while isinstance(node, (ast.Call, ast.Attribute)):
            if isinstance(node, ast.Call):
                if isinstance(node.func, ast.Attribute) and node.func.attr == "SQL" or (isinstance(node.func, ast.Name) and node.func.id == "SQL"):
                    return all(_const_expr(a) for a in node.args)
                if isinstance(node.func, ast.Attribute) and node.func.attr in ("Identifier", "Literal", "Placeholder"): return True
                node = node.func
            else: node = node.value
        return isinstance(node, ast.Name) and _safe(node, assigns, seen)          # e.g. head.format(...) where head = ALTER_ROLE if ... else CREATE_ROLE
    return False


def lint_source(src: str, filename="<mem>") -> list[str]:
    tree = ast.parse(src)
    problems = []
    for fn in [n for n in ast.walk(tree) if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Module))]:
        assigns: dict[str, list] = {}
        for st in ast.walk(fn):
            if isinstance(st, ast.Assign):
                for t in st.targets:
                    if isinstance(t, ast.Name): assigns.setdefault(t.id, []).append(st.value)
            elif isinstance(st, ast.AugAssign) and isinstance(st.target, ast.Name):
                assigns.setdefault(st.target.id, []).append(ast.BinOp(left=ast.Name(id=st.target.id), op=st.op, right=st.value))
        for st in ast.walk(fn):
            if isinstance(st, ast.Call) and isinstance(st.func, ast.Attribute) and st.func.attr in EXEC_NAMES and st.args:
                a = st.args[0]
                if ast.unparse(a) in {x for f_, x in ALLOWED_EXEC if filename.endswith(f_)}: continue
                if not _safe(a, assigns): problems.append(f"{filename}:{st.lineno}: {st.func.attr}() with non-constant SQL: {ast.unparse(a)[:90]}")
    return sorted(set(problems))


def test_lint_flags_unsafe_and_accepts_safe_constructions():
    bad = ['cur.execute(f"SELECT * FROM t WHERE a = {x}")', 'cur.execute("SELECT %s" % x)', 'cur.execute("SELECT " + x)', 'cur.execute("SELECT {}".format(x))',
           'cur.execute(query)', 'cur.execute(" ".join(parts))', 'cur.execute(sql.SQL(x))', 'cur.execute(sql.SQL("a " + x))', 'q = "SELECT " + x\ncur.execute(q)',
           'cur.execute(f"SELECT {COLS} {x}")', 'cur.executemany("a" + b, rows)', 'cur.execute(sql.SQL("SELECT {}").format(sql.Identifier(x)) + y)']
    good = ['cur.execute("SELECT %s", (x,))', 'cur.execute(f"SELECT {COLS} FROM t")', 'cur.execute(sql.SQL("SELECT {}").format(sql.Identifier(x)))', 'q = sql.SQL("a {}").format(sql.Literal(x))\ncur.execute(q)',
            'cur.execute("A " "B")', 'cur.execute(HEAD + " x")', 'cur.execute(sql.SQL("UPDATE {} SET {}").format(sql.Identifier("a", t), sql.SQL(", ").join(parts)))']
    for s in bad: assert lint_source(s), f"should be flagged: {s}"
    for s in good: assert not lint_source(s), f"should pass: {s} -> {lint_source(s)}"


def _py_files():
    return [p for s in SCOPES for p in sorted((ROOT / s).rglob("*.py"))]


def test_no_sql_is_built_from_variable_text_in_the_api_or_the_data_layer():
    files = _py_files()
    assert len(files) >= 12
    problems = [m for p in files for m in lint_source(p.read_text(), str(p.relative_to(ROOT)))]
    assert not problems, "\n".join(problems)


def test_the_sql_executed_by_the_api_touches_only_the_mda_schema_and_never_a_superuser_feature():
    banned = re.compile(r"\b(COPY\s+.*PROGRAM|pg_read_file|lo_import|CREATE\s+EXTENSION|SET\s+SESSION\s+AUTHORIZATION|SECURITY\s+DEFINER)\b", re.I)
    for p in (ROOT / "src/api").rglob("*.py"):
        assert not banned.search(p.read_text()), p


# ------------------------------------------------------------------------------------------------ credentials stay server-side
FORBIDDEN_IN_API = re.compile(r"MDA_SERVICE|MDA_OWNER|MDA_ADMIN|mda_service|mda_owner|mda_policy|mda_audit|service_role|SERVICE_KEY", re.I)


def test_api_code_cannot_reach_the_service_or_owner_credentials():
    for p in (ROOT / "src/api").rglob("*.py"):
        hits = FORBIDDEN_IN_API.findall(p.read_text())
        assert not hits, f"{p.relative_to(ROOT)} mentions {set(hits)}"


def test_no_browser_deliverable_or_dashboard_carries_database_credentials():
    tracked = subprocess.run(["git", "ls-files"], cwd=ROOT, capture_output=True, text=True, check=True).stdout.split()
    web = [f for f in tracked if f.endswith((".js", ".mjs", ".html", ".htm", ".map", ".css", ".svg"))]
    web += [str(p.relative_to(ROOT)) for p in (ROOT / "src/dashboard").rglob("*.py")]
    cred = re.compile(r"MDA_[A-Z_]*PASSWORD|MDA_ADMIN|service_role|SERVICE_KEY|SUPABASE_[A-Z_]*KEY|PRIVATE KEY", re.I)
    leaks = [f for f in web if cred.search((ROOT / f).read_text(errors="ignore"))]
    assert not leaks, f"credential references in browser-deliverable or dashboard files: {leaks}"
    # Streamlit renders on the server, but the dashboard must still never receive the database role credentials
    assert not [f for f in web if f.startswith("src/dashboard") and re.search(r"MDA_(AUTHENTICATOR|SERVICE|OWNER)", (ROOT / f).read_text())]


def test_no_private_keys_or_literal_secrets_are_committed():
    tracked = subprocess.run(["git", "ls-files"], cwd=ROOT, capture_output=True, text=True, check=True).stdout.split()
    pem = re.compile(r"-----BEGIN (?:RSA |EC |OPENSSH |ENCRYPTED )?PRIVATE KEY-----")
    lit = re.compile(r"""(?i)\b(password|passwd|secret|api_key|token)\s*=\s*["'][A-Za-z0-9_\-+/=]{12,}["']""")
    for f in tracked:
        if not f.endswith((".py", ".sql", ".md", ".txt", ".json", ".yaml", ".yml", ".sh", "Makefile", ".env")) or f.startswith(("tests/", "data/", ".venv")) or f.endswith(".lock"): continue
        text = (ROOT / f).read_text(errors="ignore")
        assert not pem.search(text), f"private key material in {f}"
        assert not lit.search(text), f"literal credential in {f}: {lit.search(text).group(0)[:40]}"
    assert ".env" in (ROOT / ".gitignore").read_text().split() and "*.key" in (ROOT / ".gitignore").read_text().split()


# ------------------------------------------------------------------------------------------------ nothing sensitive leaves the API
def test_responses_and_logs_contain_no_secrets_tokens_sql_or_paths(env, caplog):
    import logging
    caplog.set_level(logging.DEBUG)
    api = env.client()
    tok = M.KEYS.mint(seed.user_id("alder", "admin")); h = {"Authorization": "Bearer " + tok}
    urls = ["/healthz", "/readyz", "/v1/me", f"/v1/tenants/{TA}/clients", f"/v1/tenants/{TA}/clients/{A_CLIENT}", f"/v1/tenants/{TA}/jobs", f"/v1/tenants/{TA}/search?q=secretquery123",
            f"/v1/tenants/{TA}/export/jobs.csv", f"/v1/tenants/{TA}/jobs/{A_JOB}/objects", f"/v1/tenants/{TA}/members", f"/v1/tenants/{TA}/audit", f"/v1/tenants/{TB}/clients", "/nope"]
    bodies = []
    for u in urls:
        r = api.get(u, headers=h); bodies.append(r.text + str(dict(r.headers)))
    r = api.post(f"/v1/tenants/{TA}/clients", headers=h, json={"name": "x" * 500}); bodies.append(r.text)
    r = api.get("/v1/me", headers={"Authorization": "Bearer " + tok[:-4] + "AAAA"}); bodies.append(r.text)
    blob = "\n".join(bodies)
    secrets = [env.cluster.passwords["mda_authenticator"], env.cluster.passwords["mda_service"], str(env.cluster.sock), str(env.store_dir), "PRIVATE KEY", "Traceback", "psycopg2", "mda_service", "mda_owner", "app.actor_id"]
    for s in secrets: assert s not in blob, f"response leaked {s!r}"
    log = "\n".join(r.getMessage() for r in caplog.records if r.name.startswith("mda"))        # the application's own log records (the test client logs its own URLs)
    for s in secrets + [tok, tok.split(".")[1], tok.split(".")[2], "secretquery123", "Authorization"]: assert s not in log, f"log leaked {s!r}"
    assert "request id=" in log, "request logging is on (method, route template, status, timing)"


def test_settings_cannot_leak_the_database_password_through_repr_or_asdict_logging(env):
    s = env.settings()
    pw = s.db_password
    assert pw not in repr(s) and pw not in str(s)
