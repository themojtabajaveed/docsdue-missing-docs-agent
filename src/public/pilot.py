"""Pilot requests (M10): validation, the signed time token, storage in the site's own Postgres (schema docsdue, db/public/*.sql), and the
operator's command line. Nothing here sends email or contacts any other service. No IP address is stored. Logs carry ids and outcome codes
only, never what a visitor typed.

  python -m public.pilot list                       newest first (needs DATABASE_URL)
  python -m public.pilot export --csv               CSV on stdout; cells that a spreadsheet would run as a formula are written as text
  python -m public.pilot purge --older-than-days N  delete requests older than N days (the privacy notice's retention)"""
import argparse, csv, hashlib, hmac, logging, os, re, sys, time, unicodedata
from .settings import EMAIL

log = logging.getLogger("docsdue.pilot")
FIELDS = {"name": 100, "firm": 150, "email": 254, "message": 2000}
ALLOWED = set(FIELDS) | {"t", "website", "consent"}
MIN_SECONDS, MAX_SECONDS = 3, 2 * 3600
CONTROL = re.compile(r"[\x00-\x08\x0b-\x1f\x7f-\x9f\u200b-\u200f\u202a-\u202e\u2060-\u2064\ufeff]")


class Closed(Exception):
    """The site-wide cap is reached: nothing was stored."""


def clean(value: str, multiline: bool = False) -> str:
    value = unicodedata.normalize("NFC", value)
    if multiline: value = value.replace("\r\n", "\n").replace("\r", "\n")
    value = CONTROL.sub("", value) if not multiline else "\n".join(CONTROL.sub("", line) for line in value.split("\n"))
    return value.strip()


def make_token(secret: bytes, now: float | None = None) -> str:
    ts = str(int(now if now is not None else time.time()))
    return ts + "." + hmac.new(secret, ts.encode(), hashlib.sha256).hexdigest()


def check_token(secret: bytes, token: str, now: float | None = None) -> str | None:
    """None when the token is genuine and between 3 seconds and 2 hours old; otherwise why not."""
    now = now if now is not None else time.time()
    ts, _, mac = (token or "").partition(".")
    if not ts.isdigit() or len(ts) > 12 or not hmac.compare_digest(mac, hmac.new(secret, ts.encode(), hashlib.sha256).hexdigest()): return "bad_token"
    age = now - int(ts)
    if age < MIN_SECONDS: return "too_fast"
    if age > MAX_SECONDS: return "expired"
    return None


def validate(form: dict) -> tuple[dict, dict]:
    """(clean values, errors by field). The form arrives as {name: [values]}."""
    errors, out = {}, {}
    unknown = set(form) - ALLOWED
    if unknown or any(len(v) != 1 for v in form.values()): errors["_form"] = "unexpected fields"
    get = lambda k: (form.get(k) or [""])[0]
    for k, cap in FIELDS.items():
        raw = get(k)
        if len(raw) > cap * 4: errors[k] = f"Keep this under {cap:,} characters."; continue
        val = clean(raw, multiline=(k == "message"))
        if len(val) > cap: errors[k] = f"Keep this under {cap:,} characters."
        out[k] = val
    for k, msg in (("name", "Enter your name."), ("firm", "Enter your firm's name."), ("email", "Enter your work email.")):
        if not out.get(k) and k not in errors: errors[k] = msg
    em = out.get("email", "")
    if em and "email" not in errors and (not EMAIL.fullmatch(em) or "\n" in get("email") or "\r" in get("email")):
        errors["email"] = "Enter one email address, like name@firm.co.uk."
    if get("consent") != "yes": errors["consent"] = "Tick to confirm you agree to us using these details to reply to you."
    return out, errors


LOCAL_HOSTS = ("localhost", "127.0.0.1", "::1")


def tls_mode(url: str) -> str | None:
    """None when the URL already chooses an sslmode or the database is on this machine; otherwise "require", so a password never crosses a
    network in the clear (libpq's default, "prefer", silently falls back to plaintext)."""
    from urllib.parse import parse_qs, urlsplit
    u = urlsplit(url)
    q = parse_qs(u.query)
    if "sslmode" in q: return None
    host = (q.get("host") or [u.hostname or ""])[0]
    return None if (not host or host.startswith("/") or host in LOCAL_HOSTS) else "require"


def connect(url: str):
    """No startup options: transaction poolers (pgbouncer, Supabase's pooled connection) refuse them, so the timeouts are set per
    transaction instead (timeouts())."""
    import psycopg2
    mode = tls_mode(url)
    return psycopg2.connect(url, connect_timeout=5, application_name="docsdue-public", **({"sslmode": mode} if mode else {}))


def timeouts(cur):
    cur.execute("SET LOCAL statement_timeout = '5s'; SET LOCAL lock_timeout = '2s'")


def store(url: str, values: dict, notice_version: str, per_day: int, total: int) -> str:
    """Insert one request, unless the site-wide daily or total cap is reached (checked under a lock, so two at once cannot both pass)."""
    con = connect(url)
    try:
        with con, con.cursor() as cur:
            timeouts(cur)
            cur.execute("SELECT pg_advisory_xact_lock(hashtext('docsdue.pilot_requests'))")
            cur.execute("SELECT * FROM docsdue.request_counts()")
            day, all_ = cur.fetchone()
            if day >= per_day or all_ >= total: raise Closed()
            cur.execute("SELECT docsdue.add_request(%s, %s, %s, %s, %s)", (values["name"], values["firm"], values["email"], values.get("message", ""), notice_version))
            rid = str(cur.fetchone()[0])
        log.info("pilot_request stored id=%s", rid)
        return rid
    finally: con.close()


def neutral(cell) -> str:
    s = "" if cell is None else str(cell)
    return "'" + s if s[:1] in ("=", "+", "-", "@", "\t", "\r") else s


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="public.pilot", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("list"); ex = sub.add_parser("export"); ex.add_argument("--csv", action="store_true", required=True)
    pu = sub.add_parser("purge"); pu.add_argument("--older-than-days", type=int, required=True)
    a = ap.parse_args(argv)
    url = os.environ.get("DATABASE_URL")
    if not url: print("REFUSED: DATABASE_URL is not set", file=sys.stderr); return 2
    import psycopg2
    try: con = connect(url)
    except psycopg2.OperationalError: print("FAILED: could not connect to the database in DATABASE_URL (check it and that the database is up)", file=sys.stderr); return 1
    try:
        with con, con.cursor() as cur:
            timeouts(cur)
            if a.cmd == "purge":
                if a.older_than_days < 1: print("REFUSED: --older-than-days must be at least 1", file=sys.stderr); return 2
                cur.execute("DELETE FROM docsdue.pilot_requests WHERE created_at < now() - make_interval(days => %s)", (a.older_than_days,))
                print(f"deleted {cur.rowcount} request(s) older than {a.older_than_days} days"); return 0
            cur.execute("SELECT id, created_at, name, firm, email, message, notice_version FROM docsdue.pilot_requests ORDER BY created_at DESC")
            rows = cur.fetchall()
        if a.cmd == "list":
            for r in rows: print(f"{r[1]:%Y-%m-%d %H:%M}  {r[2]!r}  {r[3]!r}  {r[4]!r}  ({len(r[5])} characters of message)  id={r[0]}")
            print(f"{len(rows)} request(s)")
        else:
            w = csv.writer(sys.stdout)
            w.writerow(["id", "created_at", "name", "firm", "email", "message", "notice_version"])
            for r in rows: w.writerow([neutral(x) for x in (r[0], r[1].isoformat(), *r[2:])])
        return 0
    finally: con.close()


if __name__ == "__main__": sys.exit(main())
