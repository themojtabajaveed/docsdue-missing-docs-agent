"""The client upload page: /u/<token>. No sign-in; the link IS the credential (a 256-bit random token in the path, never in a query string).

Every request runs in the database as mda_link, a role with no table privilege: the link functions (migration 0006) decide everything - the link's
validity, the optional access code with its lockout, the file caps, which job a file joins - and the file goes into the M3a intake (quarantine, scan,
sandbox, state machine) like any other upload. The page is plain server-rendered HTML: no JavaScript, no third-party asset, a strict CSP.

Limits, enforced while the body streams in (never after buffering it): 20 MB per file, 10 files and 100 MB per request, bounded multipart headers.
Each file is handled on its own as soon as it has arrived, so one bad file does not lose the others. The page reveals the practice name and the period
only (founder decision): no client name, no job title. Unknown, expired and revoked links get the same page. Logs carry the route template, not the token."""
import base64, datetime as dt, hashlib, logging, pathlib, re, secrets, uuid
from urllib.parse import parse_qs
import psycopg2, psycopg2.errors
from fastapi import APIRouter, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from jinja2 import Environment, FileSystemLoader, select_autoescape
from python_multipart.multipart import MultipartParser, parse_options_header
from intake.messages import message
from .export import clean_content_type, clean_filename

log = logging.getLogger("mda.client")
HERE = pathlib.Path(__file__).resolve().parent
TOKEN_RE = re.compile(r"^[A-Za-z0-9_-]{43}$")
COOKIE = "mda_link"
MAX_FILE = 20 * 1024 * 1024
MAX_FILES_PER_REQUEST = 10
MAX_REQUEST = 100 * 1024 * 1024
MAX_FORM = 2048
CSS = (HERE / "static" / "upload.css").read_bytes()
PAGE_CSP = "default-src 'none'; style-src 'self'; img-src 'self'; form-action 'self'; frame-ancestors 'none'; base-uri 'none'"
TEMPLATES = Environment(loader=FileSystemLoader(HERE / "templates"), autoescape=select_autoescape(["html"]), trim_blocks=True, lstrip_blocks=True)
STATE_LABEL = {"quarantined": "Being checked", "clean": "Accepted", "rejected": "Not accepted", "duplicate": "Already received", "needs_attention": "Held for the practice"}


def token_hash(token: str) -> bytes: return hashlib.sha256(token.encode("ascii")).digest()


def long_date(d: dt.date) -> str: return f"{d.day} {d:%B %Y}"


class TooLarge(Exception):
    def __init__(self, what): super().__init__(what); self.what = what


def make_router(settings, db, quarantine) -> APIRouter:
    r = APIRouter()

    def page(name, status=200, **ctx):
        body = TEMPLATES.get_template(name).render(**ctx)
        return HTMLResponse(body, status_code=status, headers={"Content-Security-Policy": PAGE_CSP, "X-Robots-Tag": "noindex, nofollow"})

    def invalid(): return page("message.html", 404, title="This link is not valid any more",
                               text="Ask your accountant to send you a new link. If you were part-way through sending files, the ones already received are safe.")

    def locked(): return page("message.html", 403, title="This link is locked",
                              text="The access code was entered wrongly too many times, so the link has been locked to protect your documents. Ask your accountant for a new link.")

    def session_hash(request):
        v = request.cookies.get(COOKIE)
        if not v or not re.fullmatch(r"[A-Za-z0-9_-]{43}", v): return None
        return hashlib.sha256(v.encode()).digest()

    def view(th, sh):
        with db.link() as cur:
            cur.execute("SELECT status, practice_name, period_start, period_end, expires_at, files_remaining FROM mda.link_view(%s, %s)", (th, sh))
            st = cur.fetchone()
            files = []
            if st[0] == "ok":
                cur.execute("SELECT upload_id, filename, state, reason, received_at FROM mda.link_status(%s, %s)", (th, sh))
                files = [{"filename": f[1], "label": STATE_LABEL[f[2]], "state": f[2], "message": message(f[2], f[3])} for f in cur.fetchall()]
        return st, files

    def upload_page(token, st, files, status=200, errors=(), received=()):
        _, practice, start, end, expires, remaining = st
        return page("upload.html", status, token=token, practice=practice, period=f"{long_date(start)} to {long_date(end)}", expires=long_date(expires.date()),
                    remaining=remaining, files=files, errors=list(errors), received=list(received), max_files=min(remaining, MAX_FILES_PER_REQUEST),
                    pending=any(f["state"] == "quarantined" for f in files))

    def answer(token, st, files, **kw):
        if st[0] == "invalid": return invalid()
        if st[0] == "locked": return locked()
        if st[0] == "needs_code": return page("code.html", kw.get("status", 200), token=token, error=kw.get("code_error"))
        return upload_page(token, st, files, **{k: v for k, v in kw.items() if k in ("status", "errors", "received")})

    @r.get("/u/static/upload.css")
    def css(): return Response(CSS, media_type="text/css", headers={"Cache-Control": "public, max-age=86400", "Content-Security-Policy": "default-src 'none'"})

    @r.get("/u/{token}", response_class=HTMLResponse)
    async def show(token: str, request: Request):
        if not TOKEN_RE.match(token): return invalid()
        st, files = await run_in_threadpool(view, token_hash(token), session_hash(request))
        return answer(token, st, files)

    @r.post("/u/{token}/code", response_class=HTMLResponse)
    async def code(token: str, request: Request):
        if not TOKEN_RE.match(token): return invalid()
        body = b""
        async for c in request.stream():
            body += c
            if len(body) > MAX_FORM: return page("message.html", 413, title="That was too much", text="Please type only the access code.")
        code = (parse_qs(body.decode("utf-8", "replace")).get("code") or [""])[0]
        raw = secrets.token_urlsafe(32)
        def unlock():
            with db.link() as cur:
                cur.execute("SELECT mda.link_unlock(%s, %s, %s)", (token_hash(token), code[:64], hashlib.sha256(raw.encode()).digest()))
                return cur.fetchone()[0]
        result = await run_in_threadpool(unlock)
        if result == "invalid": return invalid()
        if result == "locked": return locked()
        if result == "wrong": return page("code.html", 400, token=token, error="That code is not right. Check the message from your accountant and try again.")
        resp = RedirectResponse(f"/u/{token}", status_code=303)
        resp.set_cookie(COOKIE, raw, max_age=3600, path=f"/u/{token}", httponly=True, secure=settings.link_cookie_secure, samesite="strict")
        return resp

    def store(token, sh, filename, ctype, data):
        sha = hashlib.sha256(data).hexdigest(); uid = uuid.uuid4(); written = False
        try:
            with db.link() as cur:
                cur.execute("SELECT upload_id, created, tenant_id FROM mda.link_add_upload(%s, %s, %s, %s, %s, %s, %s)", (token_hash(token), sh, str(uid), filename, ctype, len(data), sha))
                got, created, tid = cur.fetchone()
                if created: quarantine.put(uuid.UUID(str(tid)), uid, data); written = True
            return "received" if created else "already"
        except BaseException:
            if written: quarantine.delete(uuid.UUID(str(tid)), uid)
            raise

    @r.post("/u/{token}/files", response_class=HTMLResponse)
    async def files(token: str, request: Request):
        if not TOKEN_RE.match(token): return invalid()
        sh = session_hash(request)
        st, _ = await run_in_threadpool(view, token_hash(token), sh)              # the link decides BEFORE a byte of the body is read
        if st[0] != "ok": return answer(token, st, [])
        if st[5] < 1: return upload_page(token, st, (await run_in_threadpool(view, token_hash(token), sh))[1], 409, errors=["This link cannot take any more files. Ask your accountant if you need to send more."])
        declared = request.headers.get("content-length")
        if declared is not None and (not declared.isdigit() or int(declared) > MAX_REQUEST):
            return upload_page(token, st, [], 413, errors=["That is too much to send at once. Send at most 10 files and 100 MB at a time; each file can be up to 20 MB."])
        ctype, params = parse_options_header(request.headers.get("content-type", ""))
        if ctype != b"multipart/form-data" or b"boundary" not in params:
            return upload_page(token, st, [], 400, errors=["Your browser sent the form in a way we could not read. Please try again."])
        parts, cur_part, done, total = [], {}, [], 0
        def on_part_begin(): cur_part.clear(); cur_part.update(headers={}, data=bytearray(), field=b"", value=b"")
        def on_header_field(d, s, e): cur_part["field"] += d[s:e]
        def on_header_value(d, s, e): cur_part["value"] += d[s:e]
        def on_header_end(): cur_part["headers"][cur_part["field"].lower()] = cur_part["value"]; cur_part["field"] = b""; cur_part["value"] = b""
        def on_part_data(d, s, e):
            cur_part["data"] += d[s:e]
            if len(cur_part["data"]) > MAX_FILE: raise TooLarge("file")
        def on_part_end():
            if len(parts) >= MAX_FILES_PER_REQUEST + 2: raise TooLarge("count")
            parts.append(dict(cur_part))
        parser = MultipartParser(params[b"boundary"], {"on_part_begin": on_part_begin, "on_header_field": on_header_field, "on_header_value": on_header_value,
                                                       "on_header_end": on_header_end, "on_part_data": on_part_data, "on_part_end": on_part_end},
                                 max_size=MAX_REQUEST, max_header_count=8, max_header_size=1024)
        errors, received, too_large = [], [], False
        try:
            async for chunk in request.stream():
                total += len(chunk)
                if total > MAX_REQUEST: raise TooLarge("request")
                parser.write(chunk)
                while parts:                                                  # handle each file as soon as it is complete
                    p = parts.pop(0)
                    _, disp = parse_options_header(p["headers"].get(b"content-disposition", b""))
                    if disp.get(b"name") != b"files" or b"filename" not in disp: continue
                    raw_name = disp[b"filename"].decode("utf-8", "replace")
                    if not p["data"]:
                        if raw_name: errors.append(f"{raw_name}: the file is empty.")
                        continue
                    if len(done) >= MAX_FILES_PER_REQUEST: raise TooLarge("count")
                    name = clean_filename(raw_name) or "document"
                    try:
                        outcome = await run_in_threadpool(store, token, sh, name, clean_content_type(p["headers"].get(b"content-type", b"").decode("latin-1")), bytes(p["data"]))
                        done.append(name); received.append(f"{name}: received." if outcome == "received" else f"{name}: we already had this file.")
                    except psycopg2.Error as e:
                        if e.pgcode == "54000": errors.append(f"{name}: this link cannot take any more files."); break
                        if e.pgcode == "42501": return invalid()
                        raise
            parser.finalize()
        except TooLarge as t:
            too_large = True
            errors.append({"file": "A file was over 20 MB. Each file can be up to 20 MB; please send a smaller copy.",
                           "count": "That is too many files at once. Send at most 10 files at a time." + (" The files listed as received are safe; send the others again." if received else ""),
                           "request": "That is too much to send at once. Send at most 100 MB at a time."}[t.what])
        except Exception as e:                                                # a malformed form: what was already received stays received
            if type(e).__name__ in ("MultipartParseError", "FormParserError", "ValueError", "QuerystringParseError", "DecodeError"):
                errors.append("Your browser sent the form in a way we could not read. Please try again.")
            else: raise
        if not done and not errors: errors.append("Choose at least one file to send.")
        st2, files2 = await run_in_threadpool(view, token_hash(token), sh)
        if st2[0] != "ok": return answer(token, st2, files2)
        if errors: return upload_page(token, st2, files2, 413 if too_large else 400, errors=errors, received=received)
        return RedirectResponse(f"/u/{token}#received", status_code=303)

    return r
