"""FastAPI application. Authorization is enforced twice: the checks here give clear 401/403/404 answers, and row-level security in the
database independently refuses anything the checks might miss. Cross-tenant identifiers answer 404 (the same as 'does not exist')."""
import contextlib, datetime as dt, hashlib, json, logging, secrets, time, uuid
from decimal import Decimal
import psycopg2, psycopg2.errors
from psycopg2 import sql
from fastapi import Depends, FastAPI, HTTPException, Path, Query, Request, Response
from fastapi.concurrency import run_in_threadpool
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from mdb.store import ObjectNotFound, ObjectStore
from intake.quarantine import QuarantineWriter
from intake.messages import present_upload
import product
from .auth import AuthError, Principal, TokenVerifier
from .config import Settings
from .db import Database, SessionRejected
from . import export
from .export import attachment_header, clean_content_type, clean_filename, to_csv
from .schemas import (AliasBody, ChecklistAssign, ChecklistPolicyBody, ClientCreate, ClientPatch, DecisionBody, FactBody, JobCreate, JobPatch, LinkBody, LinkCreate,
                      ManualItemBody, PolicyBody, ReviewBody, TemplateBody, DraftCreate, DraftEdit, ApprovalBody, RejectBody, SendIntentBody, AllowlistBody,
                      ApprovalPolicyBody, HandoffBody, SendReportBody)
from dispatch import transport as sending
import hmac, os
from drafts import compose as drafting, handoff as handing
from requirements import engine as req_engine, store as req_store, template as req_template
from . import client_pages, staff_pages, review_pages
from . import queue as queue_rules

log = logging.getLogger("mda.api")
RANK = {"read_only": 0, "reviewer": 1, "admin": 2}
NEED = {"read": 0, "write": 1, "admin": 2}
CLIENT_COLS = "id, name, reference, contact_email, created_at, updated_at"
JOB_COLS = "id, client_id, title, period_start, period_end, status, created_at, updated_at"
OBJECT_COLS = "id, job_id, filename, content_type, size_bytes, sha256, created_at, created_by"
UPLOAD_COLS = ("id, job_id, filename, declared_content_type, size_bytes, sha256, state, reason, detected_type, pages, formula_cells, duplicate_of, "
               "released_object_id, preview_status, preview_pages, preview_reason, created_at, decided_at")
PREVIEW_COLS = "page, kind, width, height, size_bytes, created_at"


def err(status, code, **headers): return HTTPException(status, detail={"error": code}, headers=headers or None)


def rows(cur) -> list[dict]:
    names = [d.name for d in cur.description]
    return [dict(zip(names, r)) for r in cur.fetchall()]


def one(cur) -> dict | None:
    r = rows(cur)
    return r[0] if r else None


def like_pattern(q: str) -> str:
    return "%" + q.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"


def create_app(settings: Settings, verifier: TokenVerifier, db: Database, store: ObjectStore, quarantine: QuarantineWriter) -> FastAPI:
    if not isinstance(quarantine, QuarantineWriter): raise TypeError("the API gets a write-only quarantine handle, never a readable store")
    @contextlib.asynccontextmanager
    async def lifespan(app):
        yield
        db.close()                      # return every pooled connection to the server on shutdown

    app = FastAPI(title=product.NAME + " API", docs_url=None, redoc_url=None, openapi_url=None, lifespan=lifespan)
    bearer = HTTPBearer(auto_error=False)

    # ---------------------------------------------------------------- cross-cutting
    @app.middleware("http")
    async def envelope(request: Request, call_next):
        rid, t0 = uuid.uuid4().hex, time.monotonic()
        request.state.request_id = rid
        resp = await call_next(request)
        resp.headers.update({"X-Request-ID": rid, "X-Content-Type-Options": "nosniff", "Referrer-Policy": "no-referrer", "X-Frame-Options": "DENY"})
        resp.headers.setdefault("Cache-Control", "no-store")
        resp.headers.setdefault("Content-Security-Policy", "default-src 'none'; frame-ancestors 'none'")      # pages that need more set their own, stricter-than-web default
        route = request.scope.get("route")
        log.info("request id=%s method=%s route=%s status=%s ms=%d", rid, request.method, getattr(route, "path", "-"), resp.status_code, (time.monotonic() - t0) * 1000)
        return resp

    @app.exception_handler(HTTPException)
    async def _http(request, exc):
        body = exc.detail if isinstance(exc.detail, dict) else {"error": "error"}
        return JSONResponse(body, status_code=exc.status_code, headers=getattr(exc, "headers", None))

    @app.exception_handler(RequestValidationError)
    async def _validation(request, exc):
        fields = sorted({".".join(str(p) for p in e["loc"][1:]) or "body" for e in exc.errors()})
        return JSONResponse({"error": "invalid_request", "fields": fields}, status_code=422)       # field names only: never echo submitted values

    @app.exception_handler(SessionRejected)
    async def _session(request, exc):
        log.info("session rejected: %s", exc.reason)
        return JSONResponse({"error": "unauthorized"}, status_code=401, headers={"WWW-Authenticate": "Bearer"})

    @app.exception_handler(psycopg2.Error)
    async def _pg(request, exc):
        code = exc.pgcode or ""
        log.warning("database error id=%s pgcode=%s type=%s", request.state.request_id, code, type(exc).__name__)       # no SQL, no values
        if code == "42501": return JSONResponse({"error": "forbidden"}, status_code=403)
        if code == "23505": return JSONResponse({"error": "conflict"}, status_code=409)
        if code == "23503": return JSONResponse({"error": "invalid_reference"}, status_code=422)
        if code == "40001": return JSONResponse({"error": "version_conflict", "message": "This was changed since you loaded it. Reload and try again."}, status_code=409)
        if code == "55000": return JSONResponse({"error": "invalid_state"}, status_code=409)
        if code == "P0002": return JSONResponse({"error": "not_found"}, status_code=404)
        if code == "54000": return JSONResponse({"error": "too_many_files", "message": "This job already holds 20 files. Remove or replace one before sending more."}, status_code=409)
        if code in ("23514", "22P02", "22023", "22001", "22007", "22008", "23502"): return JSONResponse({"error": "invalid_request"}, status_code=422)
        if not code or code[:2] in ("08", "53", "57") or isinstance(exc, (psycopg2.OperationalError, psycopg2.InterfaceError)):      # no SQLSTATE = raised by the client library (connection-level)
            return JSONResponse({"error": "unavailable"}, status_code=503, headers={"Retry-After": "5"})
        return JSONResponse({"error": "internal", "request_id": request.state.request_id}, status_code=500)

    @app.exception_handler(Exception)
    async def _any(request, exc):
        log.error("unhandled id=%s type=%s", request.state.request_id, type(exc).__name__)
        return JSONResponse({"error": "internal", "request_id": request.state.request_id}, status_code=500)

    def auth(creds: HTTPAuthorizationCredentials | None = Depends(bearer)) -> Principal:
        if creds is None or creds.scheme.lower() != "bearer": raise err(401, "unauthorized", **{"WWW-Authenticate": "Bearer"})
        try: return verifier.verify(creds.credentials)
        except AuthError as e:
            log.info("token rejected: %s", e.reason)
            if e.reason == "jwks_fetch_failed": raise err(503, "unavailable")
            raise err(401, "unauthorized", **{"WWW-Authenticate": "Bearer"})

    @contextlib.contextmanager
    def tenant(principal: Principal, tid: uuid.UUID, need: str = "read", readonly: bool | None = None):
        """Open a transaction scoped to tenant `tid`. 404 if the caller has no active membership (cross-tenant ids look nonexistent), 403 if the role is too weak."""
        with db.staff(principal, tid, readonly=(need == "read") if readonly is None else readonly) as cur:
            cur.execute("SELECT role FROM mda.memberships WHERE tenant_id = %s AND user_id = %s AND revoked_at IS NULL", (str(tid), str(principal.user_id)))
            m = cur.fetchone()
            if m is None: raise err(404, "not_found")
            if m[0] == "admin" and not principal.mfa: raise err(403, "mfa_required")
            cur.execute("SELECT mda.actor_role(%s)", (str(tid),))
            role = cur.fetchone()[0]
            if role is None: raise err(404, "not_found")
            if RANK[role] < NEED[need]: raise err(403, "forbidden")
            yield cur

    def page(limit: int = Query(50, ge=1, le=200), offset: int = Query(0, ge=0, le=100_000)): return limit, offset

    # ---------------------------------------------------------------- health
    @app.get("/healthz")
    def healthz(): return {"status": "ok"}

    @app.get("/readyz")
    def readyz():
        with db.anon() as cur: cur.execute("SELECT 1")
        return {"status": "ready"}

    # ---------------------------------------------------------------- identity
    @app.get("/v1/me")
    def me(p: Principal = Depends(auth)):
        with db.staff(p, readonly=True) as cur:
            cur.execute("SELECT id, email, display_name FROM mda.users WHERE id = %s", (str(p.user_id),))
            user = one(cur)
            cur.execute("""SELECT m.tenant_id, t.name AS tenant_name, m.role FROM mda.memberships m LEFT JOIN mda.tenants t ON t.id = m.tenant_id
                           WHERE m.user_id = %s AND m.revoked_at IS NULL ORDER BY t.name""", (str(p.user_id),))
            ms = rows(cur)
        for m in ms: m["mfa_required"] = m["role"] == "admin" and not p.mfa
        return {"user": user, "mfa": p.mfa, "memberships": ms, "session_expires_at": p.expires_at}

    # ---------------------------------------------------------------- clients
    @app.get("/v1/tenants/{tid}/clients")
    def list_clients(tid: uuid.UUID, pg=Depends(page), p: Principal = Depends(auth)):
        with tenant(p, tid) as cur:
            cur.execute(f"SELECT {CLIENT_COLS} FROM mda.clients WHERE tenant_id = %s ORDER BY lower(name), id LIMIT %s OFFSET %s", (str(tid), pg[0], pg[1]))
            return {"items": rows(cur)}

    @app.post("/v1/tenants/{tid}/clients", status_code=201)
    def create_client(tid: uuid.UUID, body: ClientCreate, p: Principal = Depends(auth)):
        with tenant(p, tid, "write") as cur:
            cur.execute(f"INSERT INTO mda.clients (tenant_id, name, reference, contact_email) VALUES (%s, %s, %s, %s) RETURNING {CLIENT_COLS}",
                        (str(tid), body.name, body.reference, body.contact_email))
            return one(cur)

    @app.get("/v1/tenants/{tid}/clients/{cid}")
    def get_client(tid: uuid.UUID, cid: uuid.UUID, p: Principal = Depends(auth)):
        with tenant(p, tid) as cur:
            cur.execute(f"SELECT {CLIENT_COLS} FROM mda.clients WHERE tenant_id = %s AND id = %s", (str(tid), str(cid)))
            r = one(cur)
        if r is None: raise err(404, "not_found")
        return r

    def patch(cur, table: str, cols: str, tid, rid, fields: dict):
        q = sql.SQL("UPDATE {} SET {} WHERE tenant_id = %s AND id = %s RETURNING {}").format(
            sql.Identifier("mda", table), sql.SQL(", ").join(sql.SQL("{} = %s").format(sql.Identifier(k)) for k in fields), sql.SQL(cols))
        cur.execute(q, [*fields.values(), str(tid), str(rid)])
        r = one(cur)
        if r is None: raise err(404, "not_found")
        return r

    @app.patch("/v1/tenants/{tid}/clients/{cid}")
    def update_client(tid: uuid.UUID, cid: uuid.UUID, body: ClientPatch, p: Principal = Depends(auth)):
        with tenant(p, tid, "write") as cur:
            return patch(cur, "clients", CLIENT_COLS, tid, cid, body.model_dump(exclude_unset=True))

    # ---------------------------------------------------------------- jobs
    @app.get("/v1/tenants/{tid}/jobs")
    def list_jobs(tid: uuid.UUID, client_id: uuid.UUID | None = None, pg=Depends(page), p: Principal = Depends(auth)):
        with tenant(p, tid) as cur:
            cur.execute(f"SELECT {JOB_COLS} FROM mda.jobs WHERE tenant_id = %s AND (%s::uuid IS NULL OR client_id = %s::uuid) ORDER BY period_start DESC, id LIMIT %s OFFSET %s",
                        (str(tid), str(client_id) if client_id else None, str(client_id) if client_id else None, pg[0], pg[1]))
            return {"items": rows(cur)}

    @app.post("/v1/tenants/{tid}/jobs", status_code=201)
    def create_job(tid: uuid.UUID, body: JobCreate, p: Principal = Depends(auth)):
        with tenant(p, tid, "write") as cur:
            cur.execute(f"INSERT INTO mda.jobs (tenant_id, client_id, title, period_start, period_end, status) VALUES (%s, %s, %s, %s, %s, %s) RETURNING {JOB_COLS}",
                        (str(tid), str(body.client_id), body.title, body.period_start, body.period_end, body.status))
            return one(cur)

    @app.get("/v1/tenants/{tid}/jobs/{jid}")
    def get_job(tid: uuid.UUID, jid: uuid.UUID, p: Principal = Depends(auth)):
        with tenant(p, tid) as cur:
            cur.execute(f"SELECT {JOB_COLS} FROM mda.jobs WHERE tenant_id = %s AND id = %s", (str(tid), str(jid)))
            r = one(cur)
            if r is None: raise err(404, "not_found")
            return {**r, "delivery": job_delivery(cur, tid, jid)}

    @app.patch("/v1/tenants/{tid}/jobs/{jid}")
    def update_job(tid: uuid.UUID, jid: uuid.UUID, body: JobPatch, p: Principal = Depends(auth)):
        with tenant(p, tid, "write") as cur:
            return patch(cur, "jobs", JOB_COLS, tid, jid, body.model_dump(exclude_unset=True))

    # ---------------------------------------------------------------- search and export
    @app.get("/v1/tenants/{tid}/search")
    def search(tid: uuid.UUID, q: str = Query(..., min_length=1, max_length=100), p: Principal = Depends(auth)):
        pat = like_pattern(q.strip())
        with tenant(p, tid) as cur:
            cur.execute(f"SELECT {CLIENT_COLS} FROM mda.clients WHERE tenant_id = %s AND (lower(name) LIKE lower(%s) ESCAPE '\\' OR lower(coalesce(reference, '')) LIKE lower(%s) ESCAPE '\\') ORDER BY lower(name) LIMIT 50", (str(tid), pat, pat))
            clients = rows(cur)
            cur.execute(f"SELECT {JOB_COLS} FROM mda.jobs WHERE tenant_id = %s AND lower(title) LIKE lower(%s) ESCAPE '\\' ORDER BY period_start DESC LIMIT 50", (str(tid), pat))
            jobs = rows(cur)
        return {"clients": clients, "jobs": jobs}

    @app.get("/v1/tenants/{tid}/export/jobs.csv")
    def export_jobs(tid: uuid.UUID, p: Principal = Depends(auth)):
        with tenant(p, tid, "read", readonly=False) as cur:
            cur.execute("""SELECT c.name, c.reference, j.title, j.period_start, j.period_end, j.status FROM mda.jobs j
                           JOIN mda.clients c ON c.tenant_id = j.tenant_id AND c.id = j.client_id WHERE j.tenant_id = %s ORDER BY lower(c.name), j.period_start LIMIT %s""", (str(tid), export.MAX_EXPORT_ROWS + 1))
            data = cur.fetchall()
            if len(data) > export.MAX_EXPORT_ROWS: raise err(413, "export_too_large")
            cur.execute("SELECT mda.audit_export(%s)", (len(data),))
        body = to_csv(["client_name", "client_reference", "job_title", "period_start", "period_end", "status"], data)
        return Response(body, media_type="text/csv; charset=utf-8", headers={"Content-Disposition": 'attachment; filename="jobs-export.csv"'})

    # ---------------------------------------------------------------- files: intake (uploads land in quarantine) and released objects
    def _upload_preflight(cur, tid, jid):
        cur.execute("SELECT mda.current_environment()")
        if cur.fetchone()[0] == "production": raise err(403, "uploads_disabled")      # production stays closed until hosting exists (founder decision, M3)
        cur.execute("SELECT 1 FROM mda.jobs WHERE tenant_id = %s AND id = %s", (str(tid), str(jid)))
        if cur.fetchone() is None: raise err(404, "not_found")

    def _authorize_upload(tid, jid, p):
        """Everything that can be decided WITHOUT the file: the caller's membership and role in this tenant, MFA for admins, the environment and the job. Runs before
        a single byte of the body is read, so a non-member, a read-only member or a request for a missing job cannot make the server buffer anything."""
        with tenant(p, tid, "write") as cur: _upload_preflight(cur, tid, jid)

    def _existing_upload(p, tid, jid, sha):
        with tenant(p, tid, "write") as cur:
            cur.execute(f"SELECT {UPLOAD_COLS} FROM mda.uploads WHERE tenant_id = %s AND job_id = %s AND sha256 = %s", (str(tid), str(jid), sha))
            return one(cur)

    def _store_upload(tid, jid, filename, content_type, data, p):
        """Record the upload and deposit its bytes in quarantine in one database transaction (the queue job is created by the database in the same
        transaction). Returns (row, created). The same bytes sent to the same job again return the first upload: a client may safely retry."""
        sha = hashlib.sha256(data).hexdigest()
        prior = _existing_upload(p, tid, jid, sha)
        if prior: return prior, False
        uid = uuid.uuid4()
        written = False
        try:
            with tenant(p, tid, "write") as cur:
                _upload_preflight(cur, tid, jid)                 # again, inside the writing transaction: this check is the authoritative one
                cur.execute(f"""INSERT INTO mda.uploads (id, tenant_id, job_id, filename, declared_content_type, size_bytes, sha256, quarantine_key)
                                VALUES (%s, %s, %s, %s, %s, %s, %s, %s) RETURNING {UPLOAD_COLS}""",
                            (str(uid), str(tid), str(jid), filename, content_type, len(data), sha, f"{tid}/{uid}"))
                row = one(cur)
                quarantine.put(tid, uid, data); written = True
            return row, True
        except psycopg2.errors.UniqueViolation:
            if written: quarantine.delete(tid, uid)
            prior = _existing_upload(p, tid, jid, sha)           # a concurrent identical upload won the race: answer with it
            if prior: return prior, False
            raise
        except BaseException:
            if written: quarantine.delete(tid, uid)              # the row did not commit: do not leave an orphan file behind
            raise

    @app.post("/v1/tenants/{tid}/jobs/{jid}/uploads", status_code=202)
    async def upload(tid: uuid.UUID, jid: uuid.UUID, request: Request, response: Response, filename: str = Query(..., min_length=1, max_length=512), p: Principal = Depends(auth)):
        await run_in_threadpool(_authorize_upload, tid, jid, p)      # authorise first; only then touch the body
        limit = settings.max_upload_bytes
        declared = request.headers.get("content-length")
        if declared is not None and (not declared.isdigit() or int(declared) > limit): raise err(413, "too_large")
        chunks, total = [], 0
        async for c in request.stream():
            total += len(c)
            if total > limit: raise err(413, "too_large")
            chunks.append(c)
        data = b"".join(chunks)
        if not data: raise err(422, "empty_file")
        name = clean_filename(filename)
        if name is None: raise err(422, "invalid_request")
        row, created = await run_in_threadpool(_store_upload, tid, jid, name, clean_content_type(request.headers.get("content-type")), data, p)
        response.status_code = 202 if created else 200
        response.headers["Location"] = f"/v1/tenants/{tid}/uploads/{row['id']}"
        return present_upload(row)

    @app.get("/v1/tenants/{tid}/uploads/{uid}")
    def get_upload(tid: uuid.UUID, uid: uuid.UUID, p: Principal = Depends(auth)):
        with tenant(p, tid) as cur:
            cur.execute(f"SELECT {UPLOAD_COLS} FROM mda.uploads WHERE tenant_id = %s AND id = %s", (str(tid), str(uid)))
            r = one(cur)
        if r is None: raise err(404, "not_found")
        return present_upload(r)

    @app.get("/v1/tenants/{tid}/jobs/{jid}/uploads")
    def list_uploads(tid: uuid.UUID, jid: uuid.UUID, pg=Depends(page), p: Principal = Depends(auth)):
        with tenant(p, tid) as cur:
            cur.execute(f"SELECT {UPLOAD_COLS} FROM mda.uploads WHERE tenant_id = %s AND job_id = %s ORDER BY created_at, id LIMIT %s OFFSET %s", (str(tid), str(jid), pg[0], pg[1]))
            return {"items": [present_upload(r) for r in rows(cur)]}

    @app.get("/v1/tenants/{tid}/jobs/{jid}/objects")
    def list_objects(tid: uuid.UUID, jid: uuid.UUID, pg=Depends(page), p: Principal = Depends(auth)):
        with tenant(p, tid) as cur:
            cur.execute(f"SELECT {OBJECT_COLS} FROM mda.storage_objects WHERE tenant_id = %s AND job_id = %s ORDER BY created_at, id LIMIT %s OFFSET %s", (str(tid), str(jid), pg[0], pg[1]))
            return {"items": rows(cur)}

    @app.get("/v1/tenants/{tid}/objects/{oid}")
    def download_object(tid: uuid.UUID, oid: uuid.UUID, p: Principal = Depends(auth)):
        with tenant(p, tid, "read", readonly=False) as cur:
            cur.execute("SELECT id, filename, sha256 FROM mda.storage_objects WHERE tenant_id = %s AND id = %s", (str(tid), str(oid)))
            row = one(cur)
            if row is None: raise err(404, "not_found")
            try: data = store.get(tid, oid)
            except ObjectNotFound:
                log.error("object bytes missing for a committed row (integrity failure)")
                raise err(500, "object_missing")
            if hashlib.sha256(data).hexdigest() != row["sha256"]:
                log.error("object bytes do not match the recorded hash (integrity failure)")
                raise err(500, "object_corrupt")
            cur.execute("SELECT mda.audit_download(%s)", (str(oid),))
        return Response(data, media_type="application/octet-stream", headers={"Content-Disposition": attachment_header(row["filename"])})

    # ---------------------------------------------------------------- previews (rendered by the worker in the sandbox; see intake/preview.py)
    PREVIEW_CSP = "default-src 'none'; sandbox"

    @app.get("/v1/tenants/{tid}/uploads/{uid}/previews")
    def list_previews(tid: uuid.UUID, uid: uuid.UUID, p: Principal = Depends(auth)):
        with tenant(p, tid) as cur:
            cur.execute("SELECT preview_status, preview_pages, preview_reason FROM mda.uploads WHERE tenant_id = %s AND id = %s", (str(tid), str(uid)))
            u = one(cur)
            if u is None: raise err(404, "not_found")
            cur.execute(f"SELECT {PREVIEW_COLS} FROM mda.document_previews WHERE tenant_id = %s AND upload_id = %s ORDER BY page", (str(tid), str(uid)))
            return {"status": u["preview_status"], "pages": u["preview_pages"], "reason": u["preview_reason"], "items": rows(cur)}

    @app.get("/v1/tenants/{tid}/uploads/{uid}/previews/{pg}")
    def get_preview(tid: uuid.UUID, uid: uuid.UUID, pg: int = Path(..., ge=1, le=20), p: Principal = Depends(auth)):
        with tenant(p, tid, "read", readonly=False) as cur:
            cur.execute("SELECT id, kind, sha256 FROM mda.document_previews WHERE tenant_id = %s AND upload_id = %s AND page = %s", (str(tid), str(uid), pg))
            row = one(cur)
            if row is None: raise err(404, "not_found")
            try: data = store.get(tid, uuid.UUID(str(row["id"])))
            except ObjectNotFound:
                log.error("preview bytes missing for a committed row (integrity failure)")
                raise err(500, "object_missing")
            if hashlib.sha256(data).hexdigest() != row["sha256"]:
                log.error("preview bytes do not match the recorded hash (integrity failure)")
                raise err(500, "object_corrupt")
            cur.execute("SELECT mda.audit_preview(%s, %s)", (str(uid), pg))
        media = "image/png" if row["kind"] == "png" else "application/json"
        return Response(data, media_type=media, headers={"Content-Security-Policy": PREVIEW_CSP, "X-Content-Type-Options": "nosniff",
                                                         "Content-Disposition": "inline", "Cache-Control": "no-store"})

    # ---------------------------------------------------------------- client upload links (staff side; the client page is api/client_pages.py)
    CODE_ALPHABET = "ABCDEFGHJKMNPQRSTUVWXYZ23456789"                 # no 0/O, 1/I/L: easy to read out and type on a phone
    LINK_COLS = "id, job_id, expires_at, max_files, files_received, failed_attempts, locked_at, revoked_at, last_used_at, created_at, created_by"

    def link_status(r):
        now = dt.datetime.now(dt.timezone.utc)
        r["status"] = ("revoked" if r["revoked_at"] else "locked" if r["locked_at"] else "expired" if r["expires_at"] <= now
                       else "full" if r["files_received"] >= r["max_files"] else "active")
        return r

    @app.post("/v1/tenants/{tid}/jobs/{jid}/links", status_code=201)
    def create_link(tid: uuid.UUID, jid: uuid.UUID, body: LinkCreate, p: Principal = Depends(auth)):
        """The token (and the access code, if asked for) are returned ONCE, here. Only their hashes are stored; nothing logs them."""
        token = secrets.token_urlsafe(32)
        code = "".join(secrets.choice(CODE_ALPHABET) for _ in range(8)) if body.access_code else None
        salt = secrets.token_bytes(16) if code else None
        with tenant(p, tid, "write") as cur:
            _upload_preflight(cur, tid, jid)
            cur.execute("SELECT count(*) FROM mda.uploads WHERE tenant_id = %s AND job_id = %s AND state IN ('quarantined','clean','needs_attention')", (str(tid), str(jid)))
            remaining = 20 - cur.fetchone()[0]
            if remaining < 1: raise err(409, "too_many_files")
            max_files = body.max_files if body.max_files is not None else remaining
            if max_files > remaining: raise HTTPException(409, detail={"error": "too_many_files", "message": f"This job can take {remaining} more files."})
            cur.execute(f"""INSERT INTO mda.upload_links (tenant_id, job_id, token_hash, expires_at, max_files, code_salt, code_hash)
                            VALUES (%s, %s, %s, now() + make_interval(days => %s), %s, %s, %s) RETURNING {LINK_COLS}""",
                        (str(tid), str(jid), client_pages.token_hash(token), body.expires_in_days, max_files, salt, hashlib.sha256(salt + code.encode()).digest() if code else None))
            row = link_status(one(cur))
        path = f"/u/{token}"
        return {**row, "url_path": path, "url": settings.public_base_url + path if settings.public_base_url else None, "access_code": code,
                "shown_once": "Copy the link (and the access code, sent by a separate channel) now: neither can be shown again."}

    @app.get("/v1/tenants/{tid}/jobs/{jid}/links")
    def list_links(tid: uuid.UUID, jid: uuid.UUID, p: Principal = Depends(auth)):
        with tenant(p, tid) as cur:
            cur.execute(f"SELECT {LINK_COLS} FROM mda.upload_links WHERE tenant_id = %s AND job_id = %s ORDER BY created_at DESC, id", (str(tid), str(jid)))
            return {"items": [link_status(r) for r in rows(cur)]}

    @app.post("/v1/tenants/{tid}/links/{lid}/revoke")
    def revoke_link(tid: uuid.UUID, lid: uuid.UUID, p: Principal = Depends(auth)):
        with tenant(p, tid, "write") as cur:
            cur.execute(f"UPDATE mda.upload_links SET revoked_at = now() WHERE tenant_id = %s AND id = %s AND revoked_at IS NULL RETURNING {LINK_COLS}", (str(tid), str(lid)))
            r = one(cur)
        if r is None: raise err(404, "not_found")
        return link_status(r)

    app.include_router(client_pages.make_router(settings, db, quarantine))
    app.include_router(staff_pages.make_router())
    app.include_router(review_pages.make_router())

    # ---------------------------------------------------------------- extraction (M4): results with their evidence, review, retry, the tenant's policy
    # A 'document' here is a clean upload (its id); the extraction belongs to the released copy. Nothing here accepts a document against a requirement.
    FIELD_COLS = "name, status, source, original_text, page, quote, value_date, value_amount, currency, value_text, evidence_verified, flags, alternatives, updated_at"
    STATE_MESSAGE = {"pending": "Waiting to be read.", "extracted": "Read, and every value found was checked against the document's own text.",
                     "needs_review": "Read; some values could not be checked or can be read more than one way. A person needs to look.",
                     "failed_recoverable": "Could not be read automatically. The file is safe; it can be retried or entered by hand.",
                     "reviewed": "Checked by a person."}

    def money_text(d: Decimal | None) -> str | None:
        """Decimal as text: two places unless more are significant (1234.5000 -> '1234.50', 1.2340 -> '1.234'). Never a float."""
        if d is None: return None
        n = d.normalize()
        return f"{d:.2f}" if -n.as_tuple().exponent <= 2 else str(n)

    def present_field(f):
        out = {k: f[k] for k in ("name", "status", "source", "original_text", "page", "quote", "currency", "value_text", "evidence_verified", "flags", "alternatives")}
        out["value_date"] = f["value_date"].isoformat() if f["value_date"] else None
        out["value_amount"] = money_text(f["value_amount"])
        return out

    @app.get("/v1/tenants/{tid}/documents/{uid}/extraction")
    def get_extraction(tid: uuid.UUID, uid: uuid.UUID, p: Principal = Depends(auth)):
        with tenant(p, tid) as cur:
            cur.execute("""SELECT r.state, r.reason, r.doc_type, r.vat_number_present, r.version, r.flags, r.decided_at, r.prompt_version, r.schema_version,
                                  m.provider, m.model_id FROM mda.extraction_results r LEFT JOIN mda.model_configs m ON m.id = r.config_id
                           WHERE r.tenant_id = %s AND r.upload_id = %s""", (str(tid), str(uid)))
            r = one(cur)
            if r is None: raise err(404, "not_found")
            cur.execute(f"SELECT {FIELD_COLS} FROM mda.extraction_fields WHERE tenant_id = %s AND upload_id = %s ORDER BY name", (str(tid), str(uid)))
            fs = [present_field(f) for f in rows(cur)]
            cur.execute("SELECT outcome, count(*) AS n FROM mda.extraction_attempts WHERE tenant_id = %s AND upload_id = %s GROUP BY outcome ORDER BY outcome", (str(tid), str(uid)))
            att = {a["outcome"]: a["n"] for a in rows(cur)}
        model = {"provider": r.pop("provider"), "model_id": r.pop("model_id"), "prompt_version": r.pop("prompt_version"), "schema_version": r.pop("schema_version")}
        return {**r, "message": STATE_MESSAGE[r["state"]], "model": model if model["provider"] else None, "fields": fs, "attempts": att,
                "note": "Self-reported model confidence is not used for any decision. Accepting a document against a requirement is a separate step (M5)."}

    @app.get("/v1/tenants/{tid}/documents/{uid}/extraction/attempts")
    def get_attempts(tid: uuid.UUID, uid: uuid.UUID, include_raw: bool = False, p: Principal = Depends(auth)):
        with tenant(p, tid, "admin" if include_raw else "read") as cur:
            cur.execute("""SELECT a.id, a.run, a.seq, a.outcome, a.http_status, a.retry_after, a.model_seen, a.input_tokens, a.output_tokens, a.latency_ms, a.detail,
                                  a.created_at, m.provider, m.model_id FROM mda.extraction_attempts a LEFT JOIN mda.model_configs m ON m.id = a.config_id
                           WHERE a.tenant_id = %s AND a.upload_id = %s ORDER BY a.run, a.seq""", (str(tid), str(uid)))
            items = rows(cur)
            if include_raw:
                cur.execute("SELECT attempt_id, raw_reply FROM mda.extraction_raw_replies WHERE tenant_id = %s AND attempt_id = ANY(%s::uuid[])",
                            (str(tid), [str(i["id"]) for i in items]))
                raw = {str(k): v for k, v in cur.fetchall()}
                for i in items: i["raw_reply"] = raw.get(str(i["id"]))
        for i in items: i["retry_after"] = float(i["retry_after"]) if i["retry_after"] is not None else None
        return {"items": items}

    @app.get("/v1/tenants/{tid}/documents/{uid}/reviews")
    def list_reviews(tid: uuid.UUID, uid: uuid.UUID, p: Principal = Depends(auth)):
        with tenant(p, tid) as cur:
            cur.execute("""SELECT id, field, action, old_value, new_value, reason, result_version, created_at, created_by FROM mda.field_reviews
                           WHERE tenant_id = %s AND upload_id = %s ORDER BY created_at, id""", (str(tid), str(uid)))
            return {"items": rows(cur)}

    @app.post("/v1/tenants/{tid}/documents/{uid}/reviews")
    def post_review(tid: uuid.UUID, uid: uuid.UUID, body: ReviewBody, p: Principal = Depends(auth)):
        changes = [{k: (v.isoformat() if isinstance(v, dt.date) else v) for k, v in c.model_dump().items() if v is not None} for c in body.changes]
        with tenant(p, tid, "write") as cur:
            cur.execute("SELECT mda.review_extraction(%s, %s, %s::jsonb, %s)", (str(uid), body.version, json.dumps(changes), body.reason))
            version = cur.fetchone()[0]
            cur.execute("SELECT state FROM mda.extraction_results WHERE tenant_id = %s AND upload_id = %s", (str(tid), str(uid)))
            state = cur.fetchone()[0]
        return {"version": version, "state": state}

    @app.post("/v1/tenants/{tid}/documents/{uid}/extraction/retry", status_code=202)
    def retry_extraction(tid: uuid.UUID, uid: uuid.UUID, p: Principal = Depends(auth)):
        with tenant(p, tid, "write") as cur:
            cur.execute("SELECT mda.request_extraction_retry(%s)", (str(uid),))
            return {"version": cur.fetchone()[0], "state": "pending"}

    POLICY_COLS = "config_ids::text[] AS config_ids, max_calls_per_document, max_calls_per_job_day, max_calls_per_tenant_day, deadline_seconds, version, updated_at, updated_by"

    @app.get("/v1/tenants/{tid}/extraction-policy")
    def get_policy(tid: uuid.UUID, p: Principal = Depends(auth)):
        with tenant(p, tid) as cur:
            cur.execute(f"SELECT {POLICY_COLS} FROM mda.tenant_extraction_policy WHERE tenant_id = %s", (str(tid),))
            pol = one(cur)
            cur.execute("SELECT is_synthetic FROM mda.tenants WHERE id = %s", (str(tid),))
            purpose = "synthetic" if cur.fetchone()[0] else "real"
            cur.execute("""SELECT id, provider, model_id, supports_pdf, supports_images, prompt_version, schema_version, eval_run_id, test_endpoint, approved_by, created_at
                           FROM mda.model_configs WHERE status = 'approved' AND purpose = %s ORDER BY created_at""", (purpose,))
            available = rows(cur)
        return {"policy": pol, "available_configs": available, "data_purpose": purpose}

    @app.put("/v1/tenants/{tid}/extraction-policy")
    def put_policy(tid: uuid.UUID, body: PolicyBody, p: Principal = Depends(auth)):
        vals = (body.max_calls_per_document, body.max_calls_per_job_day, body.max_calls_per_tenant_day, body.deadline_seconds)
        with tenant(p, tid, "admin") as cur:
            cur.execute("SELECT version FROM mda.tenant_extraction_policy WHERE tenant_id = %s FOR UPDATE", (str(tid),))
            cur_v = cur.fetchone()
            ids = [str(c) for c in body.config_ids]
            cur.execute("""SELECT count(*) FROM mda.model_configs m, mda.tenants t WHERE t.id = %s AND m.id = ANY(%s::uuid[]) AND m.status = 'approved'
                           AND m.purpose = CASE WHEN t.is_synthetic THEN 'synthetic' ELSE 'real' END""", (str(tid), ids))
            if cur.fetchone()[0] != len(ids): raise err(422, "config_not_available")      # the database refuses it too (extraction_policy_guard)
            if cur_v is None:
                if body.version not in (None, 0): raise err(409, "version_conflict")
                cur.execute(f"""INSERT INTO mda.tenant_extraction_policy (tenant_id, config_ids, max_calls_per_document, max_calls_per_job_day, max_calls_per_tenant_day,
                                deadline_seconds) VALUES (%s, %s::uuid[], %s, %s, %s, %s) RETURNING {POLICY_COLS}""", (str(tid), ids, *vals))
            else:
                if body.version != cur_v[0]: raise err(409, "version_conflict")
                cur.execute(f"""UPDATE mda.tenant_extraction_policy SET config_ids = %s::uuid[], max_calls_per_document = %s, max_calls_per_job_day = %s,
                                max_calls_per_tenant_day = %s, deadline_seconds = %s, version = %s WHERE tenant_id = %s RETURNING {POLICY_COLS}""",
                            (ids, *vals, cur_v[0] + 1, str(tid)))
            return one(cur)

    # ---------------------------------------------------------------- checklist (M5): templates, the job's checklist, practitioner decisions
    TEMPLATE_COLS = "id, tenant_id IS NULL AS builtin, key, version, title, period_kind, supported_for_pilot, practitioner_reviewed, content_sha256, based_on, created_at"

    @app.get("/v1/tenants/{tid}/requirement-templates")
    def list_templates(tid: uuid.UUID, p: Principal = Depends(auth)):
        with tenant(p, tid) as cur:
            cur.execute(f"SELECT {TEMPLATE_COLS} FROM mda.requirement_templates ORDER BY tenant_id NULLS FIRST, key, version DESC")
            return {"items": rows(cur)}

    @app.get("/v1/tenants/{tid}/requirement-templates/{rid}")
    def get_template(tid: uuid.UUID, rid: uuid.UUID, p: Principal = Depends(auth)):
        with tenant(p, tid) as cur:
            cur.execute(f"SELECT {TEMPLATE_COLS}, content FROM mda.requirement_templates WHERE id = %s", (str(rid),))
            r = one(cur)
        if r is None: raise err(404, "not_found")
        return r

    @app.post("/v1/tenants/{tid}/requirement-templates", status_code=201)
    def create_template(tid: uuid.UUID, body: TemplateBody, p: Principal = Depends(auth)):
        try: t = req_template.from_dict(body.content)
        except req_template.TemplateError as e: raise HTTPException(422, detail={"error": "invalid_template", "problems": e.problems[:40]})
        if t.content["practitioner_reviewed"]: raise HTTPException(422, detail={"error": "invalid_template", "problems": ["a practice copy cannot mark itself practitioner-reviewed (decision 1)"]})
        with tenant(p, tid, "admin") as cur:
            if body.based_on is not None:
                cur.execute("SELECT 1 FROM mda.requirement_templates WHERE id = %s", (str(body.based_on),))
                if cur.fetchone() is None: raise err(422, "invalid_reference")
            cur.execute("SELECT coalesce(max(version), 0) FROM mda.requirement_templates WHERE tenant_id = %s AND key = %s", (str(tid), t.key))
            v = cur.fetchone()[0] + 1
            cur.execute(f"""INSERT INTO mda.requirement_templates (tenant_id, key, version, title, period_kind, supported_for_pilot, practitioner_reviewed, content, content_sha256, based_on)
                            VALUES (%s, %s, %s, %s, %s, %s, false, %s::jsonb, %s, %s) RETURNING {TEMPLATE_COLS}""",
                        (str(tid), t.key, v, t.content["title"], t.content["period_kind"], t.content["supported_for_pilot"], json.dumps(t.content), t.sha256,
                         str(body.based_on) if body.based_on else None))
            return one(cur)

    def checklist_answer(cur, tid, jid, persist):
        try: return req_store.compute(cur, tid, jid, persist)
        except req_store.NotFound: raise err(404, "not_found")
        except req_store.NoTemplate: raise HTTPException(409, detail={"error": "no_template_assigned", "message": "Choose a requirement template for this job first."})

    @app.put("/v1/tenants/{tid}/jobs/{jid}/checklist")
    def assign_template(tid: uuid.UUID, jid: uuid.UUID, body: ChecklistAssign, p: Principal = Depends(auth)):
        with tenant(p, tid, "write") as cur:
            cur.execute("SELECT 1 FROM mda.jobs WHERE tenant_id = %s AND id = %s FOR UPDATE", (str(tid), str(jid)))
            if cur.fetchone() is None: raise err(404, "not_found")
            cur.execute("SELECT 1 FROM mda.requirement_templates WHERE id = %s", (str(body.template_id),))
            if cur.fetchone() is None: raise err(422, "template_not_available")
            cur.execute("SELECT version, template_id FROM mda.job_checklists WHERE tenant_id = %s AND job_id = %s FOR UPDATE", (str(tid), str(jid)))
            k = cur.fetchone()
            if k is None:
                if body.version not in (None, 0): raise err(409, "version_conflict")
                cur.execute("INSERT INTO mda.job_checklists (tenant_id, job_id, template_id) VALUES (%s, %s, %s)", (str(tid), str(jid), str(body.template_id)))
            else:
                if body.version != k[0]: raise err(409, "version_conflict")
                if str(k[1]) != str(body.template_id):
                    cur.execute("UPDATE mda.job_checklists SET template_id = %s, version = %s WHERE tenant_id = %s AND job_id = %s", (str(body.template_id), k[0] + 1, str(tid), str(jid)))
            return checklist_answer(cur, tid, jid, True)

    @app.get("/v1/tenants/{tid}/jobs/{jid}/requirements")
    def get_requirements(tid: uuid.UUID, jid: uuid.UUID, p: Principal = Depends(auth)):
        # reviewers and admins store the result as a snapshot (once per inputs hash); a read-only member sees the same computation without storing it
        with tenant(p, tid, "read", readonly=False) as cur:
            cur.execute("SELECT mda.actor_role(%s)", (str(tid),))
            persist = cur.fetchone()[0] in ("admin", "reviewer")
            return checklist_answer(cur, tid, jid, persist)

    def locked_inputs(cur, tid, jid, seen: str) -> dict:
        """Lock the job's checklist, gather its inputs and refuse if they changed since the caller loaded them (optimistic concurrency)."""
        cur.execute("SELECT 1 FROM mda.job_checklists WHERE tenant_id = %s AND job_id = %s FOR UPDATE", (str(tid), str(jid)))
        if cur.fetchone() is None:
            cur.execute("SELECT 1 FROM mda.jobs WHERE tenant_id = %s AND id = %s", (str(tid), str(jid)))
            if cur.fetchone() is None: raise err(404, "not_found")
            raise HTTPException(409, detail={"error": "no_template_assigned", "message": "Choose a requirement template for this job first."})
        inp = req_store.gather(cur, tid, jid)
        if req_store.inputs_sha256(inp) != seen:
            raise HTTPException(409, detail={"error": "version_conflict", "message": "The checklist changed since you loaded it. Reload and try again."})
        return inp

    @app.post("/v1/tenants/{tid}/jobs/{jid}/requirements/facts")
    def set_fact(tid: uuid.UUID, jid: uuid.UUID, body: FactBody, p: Principal = Depends(auth)):
        with tenant(p, tid, "write") as cur:
            inp = locked_inputs(cur, tid, jid, body.checklist_version)
            facts = {f["key"]: f for f in inp["template"]["content"]["facts"]}
            v = body.value
            if body.key in req_engine.ENGINE_FACTS:
                if not (v is None or isinstance(v, str)): raise HTTPException(422, detail={"error": "invalid_answer", "message": "This answer is a short text."})
            elif body.key not in facts: raise HTTPException(422, detail={"error": "unknown_question"})
            else:
                f = facts[body.key]
                ok = v is None or (f["type"] == "boolean" and isinstance(v, bool)) or (f["type"] == "choice" and isinstance(v, str) and v in f["options"]) \
                     or (f["type"] == "list" and isinstance(v, list))
                if not ok: raise HTTPException(422, detail={"error": "invalid_answer", "message": f"This question takes a {f['type']}" + (f" (one of {', '.join(f['options'])})" if f["type"] == "choice" else "") + "."})
            cur.execute("INSERT INTO mda.job_facts (tenant_id, job_id, key, value, reason) VALUES (%s, %s, %s, %s::jsonb, %s)",
                        (str(tid), str(jid), body.key, None if v is None else json.dumps(v), body.reason))
            return checklist_answer(cur, tid, jid, True)

    @app.post("/v1/tenants/{tid}/jobs/{jid}/requirements/links")
    def link_evidence(tid: uuid.UUID, jid: uuid.UUID, body: LinkBody, p: Principal = Depends(auth)):
        with tenant(p, tid, "write") as cur:
            inp = locked_inputs(cur, tid, jid, body.checklist_version)
            cur_item = req_store.current_item(inp, body.item_key)
            if cur_item is None: raise HTTPException(422, detail={"error": "unknown_item"})
            doc = next((d for d in inp["documents"] if d["id"] == str(body.upload_id)), None)
            if doc is None: raise err(404, "not_found")
            if body.action == "accept" and doc["upload_state"] != "clean":
                raise HTTPException(409, detail={"error": "invalid_state", "message": "Only a released (clean) document can be accepted as evidence."})
            cur.execute("INSERT INTO mda.evidence_links (tenant_id, job_id, item_key, upload_id, action, item_sha256, reason) VALUES (%s, %s, %s, %s, %s, %s, %s)",
                        (str(tid), str(jid), body.item_key, str(body.upload_id), body.action, cur_item["sha256"], body.reason))
            return checklist_answer(cur, tid, jid, True)

    @app.post("/v1/tenants/{tid}/jobs/{jid}/requirements/decisions")
    def decide(tid: uuid.UUID, jid: uuid.UUID, body: DecisionBody, p: Principal = Depends(auth)):
        with tenant(p, tid, "write") as cur:
            inp = locked_inputs(cur, tid, jid, body.checklist_version)
            cur_item = req_store.current_item(inp, body.item_key)
            if cur_item is None: raise HTTPException(422, detail={"error": "unknown_item"})
            if body.action == "confirm_set_complete":
                if cur_item["item"]["kind"] != "collection": raise HTTPException(422, detail={"error": "not_a_set", "message": "Only a set of documents (for example all sales invoices) is confirmed complete."})
                t, job = req_store.to_engine(inp)
                now = next(i for i in req_engine.evaluate(t, job)["items"] if i["key"] == body.item_key)
                if not now["evidence"]: raise HTTPException(422, detail={"error": "nothing_accepted", "message": "Accept at least one document first, or waive the item with a reason."})
            cur.execute("INSERT INTO mda.requirement_decisions (tenant_id, job_id, item_key, action, item_sha256, reason) VALUES (%s, %s, %s, %s, %s, %s)",
                        (str(tid), str(jid), body.item_key, body.action, cur_item["sha256"], body.reason))
            return checklist_answer(cur, tid, jid, True)

    @app.post("/v1/tenants/{tid}/jobs/{jid}/requirements/manual-items")
    def add_manual_item(tid: uuid.UUID, jid: uuid.UUID, body: ManualItemBody, p: Principal = Depends(auth)):
        with tenant(p, tid, "write") as cur:
            locked_inputs(cur, tid, jid, body.checklist_version)
            cur.execute("INSERT INTO mda.job_manual_items (tenant_id, job_id, item_key, label, request, severity, reason) VALUES (%s, %s, %s, %s, %s, %s, %s)",
                        (str(tid), str(jid), f"manual_{body.key}", body.label, body.request, body.severity, body.reason))
            return checklist_answer(cur, tid, jid, True)

    @app.get("/v1/tenants/{tid}/jobs/{jid}/requirements/history")
    def requirement_history(tid: uuid.UUID, jid: uuid.UUID, p: Principal = Depends(auth)):
        with tenant(p, tid) as cur:
            cur.execute("SELECT 1 FROM mda.jobs WHERE tenant_id = %s AND id = %s", (str(tid), str(jid)))
            if cur.fetchone() is None: raise err(404, "not_found")
            out, args = {}, (str(tid), str(jid))
            cur.execute("SELECT seq, key, value, reason, created_at, created_by FROM mda.job_facts WHERE tenant_id = %s AND job_id = %s ORDER BY seq", args)
            out["facts"] = rows(cur)
            cur.execute("SELECT seq, item_key, upload_id, action, item_sha256, reason, created_at, created_by FROM mda.evidence_links WHERE tenant_id = %s AND job_id = %s ORDER BY seq", args)
            out["links"] = rows(cur)
            cur.execute("SELECT seq, item_key, action, item_sha256, reason, created_at, created_by FROM mda.requirement_decisions WHERE tenant_id = %s AND job_id = %s ORDER BY seq", args)
            out["decisions"] = rows(cur)
            cur.execute("SELECT item_key, label, request, severity, reason, created_at, created_by FROM mda.job_manual_items WHERE tenant_id = %s AND job_id = %s ORDER BY created_at, id", args)
            out["manual_items"] = rows(cur)
            cur.execute("SELECT id, inputs_sha256, template_sha256, engine_version, created_at, created_by FROM mda.checklist_snapshots WHERE tenant_id = %s AND job_id = %s ORDER BY created_at DESC LIMIT 50", (str(tid), str(jid)))
            out["snapshots"] = rows(cur)
            return out

    @app.get("/v1/tenants/{tid}/checklist-snapshots/{sid}")
    def get_snapshot(tid: uuid.UUID, sid: uuid.UUID, p: Principal = Depends(auth)):
        with tenant(p, tid) as cur:
            cur.execute("SELECT id, job_id, template_id, template_sha256, engine_version, inputs_sha256, result, created_at, created_by FROM mda.checklist_snapshots WHERE tenant_id = %s AND id = %s", (str(tid), str(sid)))
            r = one(cur)
        if r is None: raise err(404, "not_found")
        return r

    @app.get("/v1/tenants/{tid}/checklist-policy")
    def get_checklist_policy(tid: uuid.UUID, p: Principal = Depends(auth)):
        with tenant(p, tid) as cur:
            cur.execute("SELECT auto_accept, reason, version, updated_at, updated_by FROM mda.tenant_checklist_policy WHERE tenant_id = %s", (str(tid),))
            r = one(cur)
        return r or {"auto_accept": False, "reason": None, "version": 0, "note": "Default: a person accepts every document."}

    @app.put("/v1/tenants/{tid}/checklist-policy")
    def put_checklist_policy(tid: uuid.UUID, body: ChecklistPolicyBody, p: Principal = Depends(auth)):
        with tenant(p, tid, "admin") as cur:
            cur.execute("SELECT version FROM mda.tenant_checklist_policy WHERE tenant_id = %s FOR UPDATE", (str(tid),))
            r = cur.fetchone()
            if r is None:
                if body.version not in (None, 0): raise err(409, "version_conflict")
                cur.execute("INSERT INTO mda.tenant_checklist_policy (tenant_id, auto_accept, reason) VALUES (%s, %s, %s) RETURNING auto_accept, reason, version", (str(tid), body.auto_accept, body.reason))
            else:
                if body.version != r[0]: raise err(409, "version_conflict")
                cur.execute("UPDATE mda.tenant_checklist_policy SET auto_accept = %s, reason = %s, version = %s WHERE tenant_id = %s RETURNING auto_accept, reason, version",
                            (body.auto_accept, body.reason, r[0] + 1, str(tid)))
            return one(cur)

    @app.get("/v1/tenants/{tid}/approval-policy")
    def get_approval_policy(tid: uuid.UUID, p: Principal = Depends(auth)):
        with tenant(p, tid) as cur:
            cur.execute("SELECT four_eyes, reason, version, last_enabled_at, updated_at, updated_by FROM mda.tenant_approval_policy WHERE tenant_id = %s", (str(tid),))
            r = one(cur)
        return r or {"four_eyes": False, "reason": None, "version": 0, "note": "Default: a single reviewer or admin approves (four-eyes is off)."}

    @app.put("/v1/tenants/{tid}/approval-policy")
    def put_approval_policy(tid: uuid.UUID, body: ApprovalPolicyBody, p: Principal = Depends(auth)):
        """R44: four-eyes is an optional per-practice setting; an admin (with MFA) switches it, with a reason. Audited."""
        with tenant(p, tid, "admin") as cur:
            cur.execute("SELECT version FROM mda.tenant_approval_policy WHERE tenant_id = %s FOR UPDATE", (str(tid),))
            r = cur.fetchone()
            if r is None:
                if body.version not in (None, 0): raise err(409, "version_conflict")
                cur.execute("INSERT INTO mda.tenant_approval_policy (tenant_id, four_eyes, reason) VALUES (%s, %s, %s) RETURNING four_eyes, reason, version, last_enabled_at", (str(tid), body.four_eyes, body.reason))
            else:
                if body.version != r[0]: raise err(409, "version_conflict")
                cur.execute("UPDATE mda.tenant_approval_policy SET four_eyes = %s, reason = %s, version = %s WHERE tenant_id = %s RETURNING four_eyes, reason, version, last_enabled_at",
                            (body.four_eyes, body.reason, r[0] + 1, str(tid)))
            return one(cur)

    @app.get("/v1/tenants/{tid}/clients/{cid}/aliases")
    def list_aliases(tid: uuid.UUID, cid: uuid.UUID, p: Principal = Depends(auth)):
        with tenant(p, tid) as cur:
            cur.execute("SELECT id, alias, revoked_at, created_at, created_by FROM mda.client_aliases WHERE tenant_id = %s AND client_id = %s ORDER BY created_at", (str(tid), str(cid)))
            return {"items": rows(cur)}

    @app.post("/v1/tenants/{tid}/clients/{cid}/aliases", status_code=201)
    def add_alias(tid: uuid.UUID, cid: uuid.UUID, body: AliasBody, p: Principal = Depends(auth)):
        with tenant(p, tid, "admin") as cur:
            cur.execute("SELECT 1 FROM mda.clients WHERE tenant_id = %s AND id = %s", (str(tid), str(cid)))
            if cur.fetchone() is None: raise err(404, "not_found")
            cur.execute("INSERT INTO mda.client_aliases (tenant_id, client_id, alias) VALUES (%s, %s, %s) RETURNING id, alias, revoked_at, created_at", (str(tid), str(cid), body.alias))
            return one(cur)

    @app.post("/v1/tenants/{tid}/clients/{cid}/aliases/{aid}/revoke")
    def revoke_alias(tid: uuid.UUID, cid: uuid.UUID, aid: uuid.UUID, p: Principal = Depends(auth)):
        with tenant(p, tid, "admin") as cur:
            cur.execute("UPDATE mda.client_aliases SET revoked_at = now() WHERE tenant_id = %s AND client_id = %s AND id = %s AND revoked_at IS NULL RETURNING id, alias, revoked_at", (str(tid), str(cid), str(aid)))
            r = one(cur)
        if r is None: raise err(404, "not_found")
        return r

    # ---------------------------------------------------------------- drafts and approval (M6): review-only; nothing here sends anything
    DRAFT_COLS = "id, job_id, version, based_on, snapshot_id, checklist_version, recipient, subject, body, message_sha256, items, origin, created_at, created_by"
    DECISION_COLS = "id, draft_id, action, message_sha256, recipient, checklist_version, reason, created_at, created_by"

    def draft_state(cur, tid, d):
        """A draft with its decision and, for an approval, every reason it can no longer be used."""
        cur.execute("SELECT max(version) FROM mda.chase_drafts WHERE tenant_id = %s AND job_id = %s", (str(tid), str(d["job_id"])))
        latest = cur.fetchone()[0]
        cur.execute(f"SELECT {DECISION_COLS} FROM mda.draft_decisions WHERE tenant_id = %s AND draft_id = %s", (str(tid), str(d["id"])))
        dec = one(cur)
        cur.execute("SELECT c.contact_email FROM mda.jobs j JOIN mda.clients c ON c.tenant_id = j.tenant_id AND c.id = j.client_id WHERE j.tenant_id = %s AND j.id = %s", (str(tid), str(d["job_id"])))
        email = cur.fetchone()[0]
        role = None
        if dec:
            cur.execute("SELECT mda.member_role(%s, %s)", (str(tid), str(dec["created_by"])))          # visible to every member, not only admins (0011)
            role = cur.fetchone()[0]
        try: current = req_store.inputs_sha256(req_store.gather(cur, tid, d["job_id"]))
        except (req_store.NotFound, req_store.NoTemplate): current = None
        cur.execute("SELECT four_eyes, last_enabled_at FROM mda.tenant_approval_policy WHERE tenant_id = %s", (str(tid),))
        pol = cur.fetchone() or (False, None)
        stale = drafting.staleness(d, latest, dec, current, email, role, four_eyes_since=pol[1]) if dec and dec["action"] == "approve" else []
        status = "rejected" if dec and dec["action"] == "reject" else ("approved" if dec and not stale else "approval_stale" if dec else
                 "superseded" if d["version"] != latest else "awaiting_approval")
        return {**d, "latest_version": latest, "is_latest": d["version"] == latest, "decision": dec, "status": status, "stale_reasons": stale,
                "stale_text": [drafting.STALE_TEXT[s] for s in stale], "checklist_is_current": current == d["checklist_version"],
                "four_eyes": bool(pol[0]), "handoff": handoff_state(cur, tid, d, dec, status),
                "sent": False, "note": "The system does not send this message. An approved draft is handed to a person, who sends it from their own mailbox."}

    REPORT_TEXT = {"sent_unchanged": "reported sent unchanged", "sent_changed": "reported sent with changes", "not_sent": "reported not sent",
                   "not_delivered": "reported NOT DELIVERED (bounced)"}
    OUTCOME_TEXT = {None: "Not handed off yet.", "handed_off": "Opened for sending, not confirmed. The system cannot see whether it was sent.",
                    "sent_unchanged": "Sent from a person's own mailbox, unchanged (reported by staff; the system cannot see it).",
                    "sent_changed": "Sent from a person's own mailbox with changes (reported by staff; the system cannot see it).",
                    "not_sent": "Opened but not sent (reported by staff).",
                    "not_delivered": "Failed: not delivered. The message bounced (reported by staff). It will not be retried; make a new chase."}

    def handoff_state(cur, tid, d, dec, status):
        """What happened after approval, as far as the system can know: hand-offs it made, and what staff report (never what Gmail did)."""
        out = {"opened": {}, "opened_count": 0, "reports": [], "outcome": None, "system_send": False, "options": None}
        if dec and dec["action"] == "approve":
            cur.execute("SELECT kind, count(*) FROM mda.draft_handoffs WHERE tenant_id = %s AND decision_id = %s GROUP BY kind", (str(tid), str(dec["id"])))
            out["opened"] = {k: n for k, n in cur.fetchall()}; out["opened_count"] = sum(out["opened"].values())
            cur.execute("""SELECT r.kind, r.seq, r.note, r.created_at, coalesce(mda.member_name(r.tenant_id, r.created_by), 'a member') FROM mda.staff_send_reports r
                           WHERE r.tenant_id = %s AND r.decision_id = %s ORDER BY r.created_at, r.seq""", (str(tid), str(dec["id"])))
            out["reports"] = [{"kind": k, "seq": q, "note": n, "at": a.isoformat(), "by": b, "text": REPORT_TEXT[k]} for k, q, n, a, b in cur.fetchall()]
            cur.execute("SELECT 1 FROM mda.send_intents WHERE tenant_id = %s AND decision_id = %s", (str(tid), str(dec["id"])))
            out["system_send"] = cur.fetchone() is not None
            kinds = [r["kind"] for r in out["reports"]]
            outcomes = [r for r in out["reports"] if r["kind"] != "not_delivered"]
            out["outcome"] = ("not_delivered" if "not_delivered" in kinds else max(outcomes, key=lambda r: r["seq"])["kind"] if outcomes else
                              "handed_off" if out["opened_count"] else None)
            if status == "approved" and not out["system_send"]:
                opts = handing.options(d["recipient"], d["subject"], d["body"])
                out["options"] = {k: {**v, "text": handing.NO_LINK_TEXT.get(v.get("reason"))} for k, v in opts.items()}
        out["outcome_text"] = OUTCOME_TEXT[out["outcome"]]
        if out["opened_count"] > 1: out["warning"] = f"Opened {out['opened_count']} times. Send it only once."
        return out

    def job_delivery(cur, tid, jid):
        """R47: the job is flagged 'not delivered' when its most recent chase (the latest draft version that was handed off or sent) bounced. The flag
        stays until a newer chase goes out; nothing is retried."""
        cur.execute("""SELECT d.version, x.decision_id FROM (
                           SELECT h.draft_id, h.decision_id FROM mda.draft_handoffs h WHERE h.tenant_id = %s AND h.job_id = %s
                           UNION SELECT s.draft_id, s.decision_id FROM mda.send_intents s WHERE s.tenant_id = %s AND s.job_id = %s) x
                       JOIN mda.chase_drafts d ON d.tenant_id = %s AND d.id = x.draft_id ORDER BY d.version DESC LIMIT 1""", (str(tid), str(jid)) * 2 + (str(tid),))
        r = cur.fetchone()
        if r is None: return {"not_delivered": False, "text": None}
        version, dec = r
        cur.execute("""SELECT r.created_at, coalesce(mda.member_name(r.tenant_id, r.created_by), 'a member'), r.note FROM mda.staff_send_reports r
                       WHERE r.tenant_id = %s AND r.decision_id = %s AND r.kind = 'not_delivered'""", (str(tid), str(dec)))
        nd = cur.fetchone()
        if nd: return {"not_delivered": True, "draft_version": version, "at": nd[0].isoformat(), "text": f"Not delivered: draft version {version} bounced (reported by {nd[1]}: {nd[2]}). Not retried."}
        cur.execute("SELECT updated_at FROM mda.send_intents WHERE tenant_id = %s AND decision_id = %s AND state = 'bounced'", (str(tid), str(dec)))
        b = cur.fetchone()
        if b: return {"not_delivered": True, "draft_version": version, "at": b[0].isoformat(), "text": f"Not delivered: draft version {version} bounced (the provider reported it). Not retried."}
        return {"not_delivered": False, "draft_version": version, "text": None}

    def load_draft(cur, tid, did):
        cur.execute(f"SELECT {DRAFT_COLS} FROM mda.chase_drafts WHERE tenant_id = %s AND id = %s", (str(tid), str(did)))
        d = one(cur)
        if d is None: raise err(404, "not_found")
        return d

    @app.post("/v1/tenants/{tid}/jobs/{jid}/drafts", status_code=201)
    def create_draft(tid: uuid.UUID, jid: uuid.UUID, body: DraftCreate, p: Principal = Depends(auth)):
        with tenant(p, tid, "write") as cur:
            locked_inputs(cur, tid, jid, body.checklist_version)
            ck = req_store.compute(cur, tid, jid, True)
            cur.execute("""SELECT c.name, c.contact_email, t.name FROM mda.jobs j JOIN mda.clients c ON c.tenant_id = j.tenant_id AND c.id = j.client_id
                           JOIN mda.tenants t ON t.id = j.tenant_id WHERE j.tenant_id = %s AND j.id = %s""", (str(tid), str(jid)))
            cname, email, practice = cur.fetchone()
            if not email: raise HTTPException(422, detail={"error": "no_contact_email", "message": "Add the client's contact email before drafting a request."})
            try: msg = drafting.compose(ck, cname, practice, email)
            except ValueError: raise HTTPException(409, detail={"error": "nothing_to_request", "message": "Nothing on the checklist is missing, so there is nothing to ask the client for."})
            cur.execute("SELECT coalesce(max(version), 0) + 1 FROM mda.chase_drafts WHERE tenant_id = %s AND job_id = %s", (str(tid), str(jid)))
            v = cur.fetchone()[0]
            cur.execute(f"""INSERT INTO mda.chase_drafts (tenant_id, job_id, version, snapshot_id, checklist_version, recipient, subject, body, items, origin)
                            VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s::jsonb, 'generated') RETURNING {DRAFT_COLS}""",
                        (str(tid), str(jid), v, ck["snapshot"]["id"], ck["checklist_version"], msg["recipient"], msg["subject"], msg["body"], json.dumps(msg["items"])))
            return draft_state(cur, tid, one(cur))

    @app.get("/v1/tenants/{tid}/jobs/{jid}/drafts")
    def list_drafts(tid: uuid.UUID, jid: uuid.UUID, p: Principal = Depends(auth)):
        with tenant(p, tid) as cur:
            cur.execute("SELECT 1 FROM mda.jobs WHERE tenant_id = %s AND id = %s", (str(tid), str(jid)))
            if cur.fetchone() is None: raise err(404, "not_found")
            cur.execute(f"SELECT {DRAFT_COLS} FROM mda.chase_drafts WHERE tenant_id = %s AND job_id = %s ORDER BY version DESC", (str(tid), str(jid)))
            return {"items": [draft_state(cur, tid, d) for d in rows(cur)]}

    @app.get("/v1/tenants/{tid}/drafts/{did}")
    def get_draft(tid: uuid.UUID, did: uuid.UUID, p: Principal = Depends(auth)):
        with tenant(p, tid) as cur: return draft_state(cur, tid, load_draft(cur, tid, did))

    @app.post("/v1/tenants/{tid}/drafts/{did}/versions", status_code=201)
    def edit_draft(tid: uuid.UUID, did: uuid.UUID, body: DraftEdit, p: Principal = Depends(auth)):
        with tenant(p, tid, "write") as cur:
            d = load_draft(cur, tid, did)
            cur.execute("SELECT 1 FROM mda.job_checklists WHERE tenant_id = %s AND job_id = %s FOR UPDATE", (str(tid), str(d["job_id"])))
            if body.version != d["version"]: raise err(409, "version_conflict")
            cur.execute(f"""INSERT INTO mda.chase_drafts (tenant_id, job_id, version, based_on, snapshot_id, checklist_version, recipient, subject, body, items, origin)
                            VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s::jsonb, 'edited') RETURNING {DRAFT_COLS}""",
                        (str(tid), str(d["job_id"]), d["version"] + 1, str(d["id"]), str(d["snapshot_id"]), d["checklist_version"], d["recipient"], body.subject, body.body, json.dumps(d["items"])))
            return draft_state(cur, tid, one(cur))

    @app.post("/v1/tenants/{tid}/drafts/{did}/approvals", status_code=201)
    def approve_draft(tid: uuid.UUID, did: uuid.UUID, body: ApprovalBody, p: Principal = Depends(auth)):
        with tenant(p, tid, "write") as cur:
            d = load_draft(cur, tid, did)
            cur.execute("SELECT 1 FROM mda.job_checklists WHERE tenant_id = %s AND job_id = %s FOR UPDATE", (str(tid), str(d["job_id"])))
            current = req_store.inputs_sha256(req_store.gather(cur, tid, d["job_id"]))
            if current != d["checklist_version"] or body.checklist_version != current:
                raise HTTPException(409, detail={"error": "checklist_changed", "message": "The checklist changed since this draft was made. Make a new draft from the current checklist."})
            if body.message_sha256 != d["message_sha256"]:
                raise HTTPException(409, detail={"error": "message_changed", "message": "This is not the message you read. Reload the draft."})
            cur.execute("SELECT c.contact_email FROM mda.jobs j JOIN mda.clients c ON c.tenant_id = j.tenant_id AND c.id = j.client_id WHERE j.tenant_id = %s AND j.id = %s", (str(tid), str(d["job_id"])))
            if cur.fetchone()[0] != d["recipient"]:
                raise HTTPException(409, detail={"error": "contact_changed", "message": "The client's contact address changed. Make a new draft."})
            cur.execute("SELECT 1 FROM mda.draft_decisions WHERE tenant_id = %s AND draft_id = %s", (str(tid), str(did)))
            if cur.fetchone(): raise HTTPException(409, detail={"error": "already_decided", "message": "This draft version already has a decision."})
            cur.execute("SELECT four_eyes FROM mda.tenant_approval_policy WHERE tenant_id = %s", (str(tid),))
            pol = cur.fetchone()
            if pol and pol[0] and str(d["created_by"]) == str(p.user_id):
                raise HTTPException(403, detail={"error": "four_eyes_required", "message": "This practice requires a second person to approve. You wrote this version, so a colleague must approve it."})
            cur.execute("INSERT INTO mda.draft_decisions (tenant_id, job_id, draft_id, action, message_sha256, recipient, checklist_version) VALUES (%s, %s, %s, 'approve', %s, %s, %s)",
                        (str(tid), str(d["job_id"]), str(did), d["message_sha256"], d["recipient"], d["checklist_version"]))
            return draft_state(cur, tid, d)

    @app.post("/v1/tenants/{tid}/drafts/{did}/rejections", status_code=201)
    def reject_draft(tid: uuid.UUID, did: uuid.UUID, body: RejectBody, p: Principal = Depends(auth)):
        with tenant(p, tid, "write") as cur:
            d = load_draft(cur, tid, did)
            if body.message_sha256 != d["message_sha256"]: raise HTTPException(409, detail={"error": "message_changed", "message": "This is not the message you read. Reload the draft."})
            cur.execute("SELECT 1 FROM mda.draft_decisions WHERE tenant_id = %s AND draft_id = %s", (str(tid), str(did)))
            if cur.fetchone(): raise HTTPException(409, detail={"error": "already_decided", "message": "This draft version already has a decision."})
            cur.execute("INSERT INTO mda.draft_decisions (tenant_id, job_id, draft_id, action, message_sha256, recipient, checklist_version, reason) VALUES (%s, %s, %s, 'reject', %s, %s, %s, %s)",
                        (str(tid), str(d["job_id"]), str(did), d["message_sha256"], d["recipient"], d["checklist_version"], body.reason))
            return draft_state(cur, tid, d)

    @app.get("/v1/tenants/{tid}/drafts/{did}/export")
    def export_draft(tid: uuid.UUID, did: uuid.UUID, p: Principal = Depends(auth)):
        with tenant(p, tid, "write", readonly=False) as cur:
            st = draft_state(cur, tid, load_draft(cur, tid, did))
            if st["status"] != "approved":
                raise HTTPException(409, detail={"error": "not_exportable", "status": st["status"], "reasons": st["stale_reasons"], "message": " ".join(st["stale_text"]) or "Approve the latest draft first."})
            dec = st["decision"]
            if st["handoff"]["system_send"]: raise HTTPException(409, detail={"error": "already_sent_by_system", "message": "This approval was handed to the test transport. Exporting it too would make a second message."})
            cur.execute("SELECT coalesce(mda.member_name(%s, %s), 'a reviewer')", (str(tid), str(dec["created_by"])))
            who = cur.fetchone()[0]
            cur.execute("INSERT INTO mda.draft_exports (tenant_id, job_id, draft_id, decision_id, message_sha256) VALUES (%s, %s, %s, %s, %s)",
                        (str(tid), str(st["job_id"]), str(did), str(dec["id"]), dec["message_sha256"]))
            cur.execute("INSERT INTO mda.draft_handoffs (tenant_id, job_id, draft_id, decision_id, kind, message_sha256) VALUES (%s, %s, %s, %s, 'text', %s)",
                        (str(tid), str(st["job_id"]), str(did), str(dec["id"]), dec["message_sha256"]))
            text = drafting.export_text(st, {**dec, "created_at": dec["created_at"].isoformat()}, who)
        return Response(text, media_type="text/plain; charset=utf-8", headers={"Content-Disposition": attachment_header(f"chase-v{st['version']}.txt")})

    @app.post("/v1/tenants/{tid}/drafts/{did}/handoffs", status_code=201)
    def handoff(tid: uuid.UUID, did: uuid.UUID, body: HandoffBody, p: Principal = Depends(auth)):
        """M8: hand a still-valid approval to the accountant as a Gmail compose link, a mailto: link or plain text. The system sends nothing; the
        accountant sends it from their own mailbox. Re-checked under the job's checklist lock, built from the approved fields only, recorded."""
        with tenant(p, tid, "write") as cur:
            d = load_draft(cur, tid, did)
            cur.execute("SELECT 1 FROM mda.job_checklists WHERE tenant_id = %s AND job_id = %s FOR UPDATE", (str(tid), str(d["job_id"])))
            st = draft_state(cur, tid, d)
            if st["status"] != "approved":
                raise HTTPException(409, detail={"error": "not_handoffable", "status": st["status"], "reasons": st["stale_reasons"], "message": " ".join(st["stale_text"]) or "Approve the latest draft first."})
            dec = st["decision"]
            if st["handoff"]["system_send"]: raise HTTPException(409, detail={"error": "already_sent_by_system", "message": "This approval was handed to the test transport. Handing it off too would make a second message."})
            if drafting.message_sha256(d["recipient"], d["subject"], d["body"]) != dec["message_sha256"]:
                raise HTTPException(409, detail={"error": "message_changed", "message": "This is not the message that was approved."})
            url = text = None
            if body.kind == "text":
                cur.execute("SELECT coalesce(mda.member_name(%s, %s), 'a reviewer')", (str(tid), str(dec["created_by"])))
                text = drafting.export_text(st, {**dec, "created_at": dec["created_at"].isoformat()}, cur.fetchone()[0])
            else:
                try: url = handing.build(body.kind, d["recipient"], d["subject"], d["body"])
                except handing.NoLink as e:
                    raise HTTPException(409, detail={"error": "no_link", "reason": str(e), "message": handing.NO_LINK_TEXT.get(str(e), "Use Copy text.")})
            cur.execute("INSERT INTO mda.draft_handoffs (tenant_id, job_id, draft_id, decision_id, kind, message_sha256) VALUES (%s, %s, %s, %s, %s, %s)",
                        (str(tid), str(d["job_id"]), str(did), str(dec["id"]), body.kind, dec["message_sha256"]))
            cur.execute("SELECT count(*) FROM mda.draft_handoffs WHERE tenant_id = %s AND decision_id = %s", (str(tid), str(dec["id"])))
            n = cur.fetchone()[0]
        out = {"kind": body.kind, "url": url, "text": text, "opened_count": n, "message_sha256": dec["message_sha256"], "sent_by_system": False,
               "note": "You are sending this from your own mailbox. Send it once, to this address, unchanged. The system cannot see whether it was sent."}
        if n > 1: out["warning"] = f"You opened this {n} times. Send it only once."
        return out

    @app.post("/v1/tenants/{tid}/drafts/{did}/send-report", status_code=201)
    def send_report(tid: uuid.UUID, did: uuid.UUID, body: SendReportBody, p: Principal = Depends(auth)):
        """What the accountant says happened after a hand-off (sent unchanged, sent with changes, not sent, or not delivered). One report and one
        correction per approval, plus one 'not delivered'. Allowed even if the approval went stale afterwards: they may already have sent it."""
        with tenant(p, tid, "write") as cur:
            d = load_draft(cur, tid, did)
            cur.execute("SELECT id FROM mda.draft_decisions WHERE tenant_id = %s AND draft_id = %s AND action = 'approve'", (str(tid), str(did)))
            r = cur.fetchone()
            if r is None: raise HTTPException(409, detail={"error": "not_approved", "message": "Only an approved, handed-off chase can be reported."})
            dec_id = str(r[0])
            cur.execute("SELECT 1 FROM mda.draft_handoffs WHERE tenant_id = %s AND decision_id = %s LIMIT 1", (str(tid), dec_id))
            if cur.fetchone() is None: raise HTTPException(409, detail={"error": "not_handed_off", "message": "Open it in Gmail, your mail app or copy it first."})
            cur.execute("SELECT kind FROM mda.staff_send_reports WHERE tenant_id = %s AND decision_id = %s", (str(tid), dec_id))
            prior = [k for (k,) in cur.fetchall()]
            if body.kind == "not_delivered" and "not_delivered" in prior: raise HTTPException(409, detail={"error": "already_reported", "message": "It is already recorded as not delivered."})
            if body.kind != "not_delivered":
                n = len([k for k in prior if k != "not_delivered"])
                if n >= 2: raise HTTPException(409, detail={"error": "already_reported", "message": "This report was already corrected once."})
                if n == 1 and not body.note: raise HTTPException(422, detail={"error": "correction_needs_a_note", "message": "A correction needs a note saying why."})
            cur.execute("INSERT INTO mda.staff_send_reports (tenant_id, job_id, draft_id, decision_id, kind, note) VALUES (%s, %s, %s, %s, %s, %s)",
                        (str(tid), str(d["job_id"]), str(did), dec_id, body.kind, body.note))
            return draft_state(cur, tid, d)

    @app.get("/v1/tenants/{tid}/jobs/{jid}/timeline")
    def timeline(tid: uuid.UUID, jid: uuid.UUID, p: Principal = Depends(auth)):
        with tenant(p, tid) as cur:
            a = (str(tid), str(jid))
            cur.execute("SELECT 1 FROM mda.jobs WHERE tenant_id = %s AND id = %s", a)
            if cur.fetchone() is None: raise err(404, "not_found")
            ev = []
            cur.execute("SELECT created_at, created_by, filename, state, reason FROM mda.uploads WHERE tenant_id = %s AND job_id = %s", a)
            ev += [{"at": r[0], "by": r[1], "kind": "upload", "text": f"{r[2]} received ({r[3]}{', ' + r[4] if r[4] else ''})"} for r in cur.fetchall()]
            cur.execute("""SELECT x.decided_at, x.updated_by, u.filename, x.state, x.reason FROM mda.extraction_results x JOIN mda.uploads u ON u.tenant_id = x.tenant_id AND u.id = x.upload_id
                           WHERE x.tenant_id = %s AND u.job_id = %s AND x.decided_at IS NOT NULL""", a)
            ev += [{"at": r[0], "by": r[1], "kind": "extraction", "text": f"{r[2]} read: {r[3]}{' (' + r[4] + ')' if r[4] else ''}"} for r in cur.fetchall()]
            cur.execute("""SELECT f.created_at, f.created_by, u.filename, f.field, f.action, f.reason FROM mda.field_reviews f JOIN mda.uploads u ON u.tenant_id = f.tenant_id AND u.id = f.upload_id
                           WHERE f.tenant_id = %s AND u.job_id = %s""", a)
            ev += [{"at": r[0], "by": r[1], "kind": "field_review", "text": f"{r[2]}: {r[3]} {r[4]}ed ({r[5]})"} for r in cur.fetchall()]
            cur.execute("SELECT created_at, created_by, key, value, reason FROM mda.job_facts WHERE tenant_id = %s AND job_id = %s", a)
            ev += [{"at": r[0], "by": r[1], "kind": "answer", "text": f"answered {r[2]}: {json.dumps(r[3])}" + (f" ({r[4]})" if r[4] else "")} for r in cur.fetchall()]
            cur.execute("""SELECT l.created_at, l.created_by, l.item_key, l.action, u.filename, l.reason FROM mda.evidence_links l JOIN mda.uploads u ON u.tenant_id = l.tenant_id AND u.id = l.upload_id
                           WHERE l.tenant_id = %s AND l.job_id = %s""", a)
            ev += [{"at": r[0], "by": r[1], "kind": "evidence", "text": f"{r[3]}ed {r[4]} for {r[2]} ({r[5]})"} for r in cur.fetchall()]
            cur.execute("SELECT created_at, created_by, item_key, action, reason FROM mda.requirement_decisions WHERE tenant_id = %s AND job_id = %s", a)
            ev += [{"at": r[0], "by": r[1], "kind": "decision", "text": f"{r[3].replace('_', ' ')}: {r[2]} ({r[4]})"} for r in cur.fetchall()]
            cur.execute("SELECT created_at, created_by, version, origin FROM mda.chase_drafts WHERE tenant_id = %s AND job_id = %s", a)
            ev += [{"at": r[0], "by": r[1], "kind": "draft", "text": f"draft version {r[2]} {r[3]}"} for r in cur.fetchall()]
            cur.execute("""SELECT k.created_at, k.created_by, d.version, k.action, k.reason FROM mda.draft_decisions k JOIN mda.chase_drafts d ON d.tenant_id = k.tenant_id AND d.id = k.draft_id
                           WHERE k.tenant_id = %s AND k.job_id = %s""", a)
            ev += [{"at": r[0], "by": r[1], "kind": "draft_decision", "text": f"draft version {r[2]} {r[3]}d" + (f" ({r[4]})" if r[4] else "")} for r in cur.fetchall()]
            cur.execute("""SELECT e.created_at, e.created_by, d.version FROM mda.draft_exports e JOIN mda.chase_drafts d ON d.tenant_id = e.tenant_id AND d.id = e.draft_id
                           WHERE e.tenant_id = %s AND e.job_id = %s""", a)
            ev += [{"at": r[0], "by": r[1], "kind": "export", "text": f"draft version {r[2]} exported for manual sending (not sent by the system)"} for r in cur.fetchall()]
            cur.execute("""SELECT h.created_at, h.created_by, d.version, h.kind FROM mda.draft_handoffs h JOIN mda.chase_drafts d ON d.tenant_id = h.tenant_id AND d.id = h.draft_id
                           WHERE h.tenant_id = %s AND h.job_id = %s AND h.kind <> 'text'""", a)
            ev += [{"at": r[0], "by": r[1], "kind": "handoff", "text": f"draft version {r[2]} opened {'in Gmail' if r[3] == 'gmail' else 'in a mail app'} for sending from a person's own mailbox (not sent by the system)"} for r in cur.fetchall()]
            cur.execute("""SELECT s.created_at, s.created_by, d.version, s.kind, s.seq, s.note FROM mda.staff_send_reports s JOIN mda.chase_drafts d ON d.tenant_id = s.tenant_id AND d.id = s.draft_id
                           WHERE s.tenant_id = %s AND s.job_id = %s""", a)
            ev += [{"at": r[0], "by": r[1], "kind": "send_report", "text": f"draft version {r[2]} {REPORT_TEXT[r[3]]}{' (correction)' if r[4] == 2 else ''}" + (f": {r[5]}" if r[5] else "")} for r in cur.fetchall()]
            ids = sorted({str(e["by"]) for e in ev if e["by"]})
            names = {}
            if ids:
                cur.execute("SELECT id, coalesce(display_name, email, kind) FROM mda.users WHERE id = ANY(%s::uuid[])", (ids,))
                names = {str(k): v for k, v in cur.fetchall()}
                for i in [i for i in ids if i not in names]:                # a colleague's name, for members who are not admins (0011)
                    cur.execute("SELECT mda.member_name(%s, %s)", (str(tid), i)); n = cur.fetchone()[0]
                    if n: names[i] = n
        ev.sort(key=lambda e: (e["at"], e["kind"]))
        return {"items": [{**e, "at": e["at"].isoformat(), "by": names.get(str(e["by"]), str(e["by"]))} for e in ev]}

    @app.get("/v1/tenants/{tid}/board")
    def board(tid: uuid.UUID, view: str = Query("all", pattern="^(all|outstanding|review|pending|not_delivered)$"), p: Principal = Depends(auth)):
        """Every job with its checklist summary (computed, not stored) and its latest draft, filtered: outstanding = something missing,
        review = something unclear, pending = documents still being read, not_delivered = the latest chase bounced (R47)."""
        out = []
        with tenant(p, tid) as cur:
            cur.execute("""SELECT j.id, j.title, j.period_start, j.period_end, j.status, c.name FROM mda.jobs j JOIN mda.clients c ON c.tenant_id = j.tenant_id AND c.id = j.client_id
                           WHERE j.tenant_id = %s ORDER BY j.period_end DESC, lower(j.title) LIMIT 200""", (str(tid),))
            for jid, title, ps, pe, status, cname in cur.fetchall():
                row = {"id": str(jid), "title": title, "client": cname, "period_start": ps.isoformat(), "period_end": pe.isoformat(), "status": status, "checklist": None, "latest_draft": None}
                try:
                    inp = req_store.gather(cur, tid, jid); t_, job_ = req_store.to_engine(inp); r = req_engine.evaluate(t_, job_)
                    row["checklist"] = {"summary": r["summary"], "still_being_read": len(r["documents"]["still_being_read"]), "could_not_be_read": len(r["documents"]["could_not_be_read"]),
                                        "template": r["template"]["title"], "questions": len(r["questions"])}
                except req_store.NoTemplate: pass
                cur.execute("SELECT id, version FROM mda.chase_drafts WHERE tenant_id = %s AND job_id = %s ORDER BY version DESC LIMIT 1", (str(tid), str(jid)))
                d = cur.fetchone()
                if d:
                    cur.execute(f"SELECT {DRAFT_COLS} FROM mda.chase_drafts WHERE tenant_id = %s AND id = %s", (str(tid), str(d[0])))
                    st = draft_state(cur, tid, one(cur)); row["latest_draft"] = {"id": str(d[0]), "version": d[1], "status": st["status"], "handoff": st["handoff"]["outcome"]}
                row["delivery"] = job_delivery(cur, tid, jid)
                ck = row["checklist"]
                keep = view == "all" or (view == "not_delivered" and row["delivery"]["not_delivered"]) or (ck and ((view == "outstanding" and ck["summary"]["missing"]) or (view == "review" and ck["summary"]["unclear"]) or
                                                  (view == "pending" and (ck["still_being_read"] or ck["could_not_be_read"]))))
                if keep: out.append(row)
        return {"view": view, "items": out}

    # ---------------------------------------------------------------- the review UI (M9): two READ-ONLY views over what M5-M8 already store
    LAST_ACTIVITY = """SELECT greatest(j.updated_at,
        (SELECT max(created_at) FROM mda.uploads x WHERE x.tenant_id = j.tenant_id AND x.job_id = j.id),
        (SELECT max(created_at) FROM mda.evidence_links x WHERE x.tenant_id = j.tenant_id AND x.job_id = j.id),
        (SELECT max(created_at) FROM mda.requirement_decisions x WHERE x.tenant_id = j.tenant_id AND x.job_id = j.id),
        (SELECT max(created_at) FROM mda.job_facts x WHERE x.tenant_id = j.tenant_id AND x.job_id = j.id),
        (SELECT max(created_at) FROM mda.chase_drafts x WHERE x.tenant_id = j.tenant_id AND x.job_id = j.id),
        (SELECT max(created_at) FROM mda.draft_decisions x WHERE x.tenant_id = j.tenant_id AND x.job_id = j.id),
        (SELECT max(created_at) FROM mda.draft_handoffs x WHERE x.tenant_id = j.tenant_id AND x.job_id = j.id),
        (SELECT max(created_at) FROM mda.staff_send_reports x WHERE x.tenant_id = j.tenant_id AND x.job_id = j.id)) FROM mda.jobs j WHERE j.tenant_id = %s AND j.id = %s"""

    def queue_events(cur, tid, jid, doc, did, last):
        """The timestamps an exception's age can start from (src/api/queue.py AGE_BASIS). Reads only."""
        t, j = str(tid), str(jid)
        cur.execute("""SELECT j.created_at,
                (SELECT created_at FROM mda.uploads WHERE tenant_id = %s AND id = %s),
                (SELECT max(created_at) FROM mda.uploads WHERE tenant_id = %s AND job_id = %s),
                (SELECT created_at FROM mda.chase_drafts WHERE tenant_id = %s AND id = %s),
                (SELECT max(created_at) FROM mda.draft_decisions WHERE tenant_id = %s AND draft_id = %s AND action = 'approve'),
                (SELECT min(created_at) FROM mda.draft_handoffs WHERE tenant_id = %s AND draft_id = %s),
                (SELECT max(created_at) FROM mda.staff_send_reports WHERE tenant_id = %s AND draft_id = %s)
            FROM mda.jobs j WHERE j.tenant_id = %s AND j.id = %s""", (t, str(doc) if doc else None, t, j, t, str(did) if did else None, t, str(did) if did else None,
                                                                    t, str(did) if did else None, t, str(did) if did else None, t, j))
        names = ("job_created", "document", "latest_upload", "draft_created", "approved", "first_opened", "last_report")
        return {**dict(zip(names, cur.fetchone())), "last_activity": last}

    QUEUE_MAX = 500                   # the most recent jobs by period end; the response says when there are more

    @app.get("/v1/tenants/{tid}/queue")
    def review_queue(tid: uuid.UUID, p: Principal = Depends(auth)):
        """READ-ONLY (M9). Every job with its lane, severity and one-line exception for the split-triage screen, computed from the checklist (by the
        engine, not stored), the latest draft and the delivery flag. The VAT due date is derived for display (src/api/queue.py); nothing is written."""
        out, now = [], dt.datetime.now(dt.timezone.utc)
        with tenant(p, tid) as cur:
            cur.execute("""SELECT j.id, j.title, j.period_start, j.period_end, j.status, j.created_by, c.id, c.name FROM mda.jobs j
                           JOIN mda.clients c ON c.tenant_id = j.tenant_id AND c.id = j.client_id WHERE j.tenant_id = %s ORDER BY j.period_end DESC, lower(j.title) LIMIT %s""", (str(tid), QUEUE_MAX + 1))
            jobs = cur.fetchall(); truncated = len(jobs) > QUEUE_MAX
            for jid, title, ps, pe, status, owner, cid, cname in jobs[:QUEUE_MAX]:
                r = None
                try:
                    inp = req_store.gather(cur, tid, jid); t_, job_ = req_store.to_engine(inp); r = req_engine.evaluate(t_, job_)
                except req_store.NoTemplate: pass
                cur.execute("SELECT id FROM mda.chase_drafts WHERE tenant_id = %s AND job_id = %s ORDER BY version DESC LIMIT 1", (str(tid), str(jid)))
                d = cur.fetchone(); latest = None
                if d:
                    cur.execute(f"SELECT {DRAFT_COLS} FROM mda.chase_drafts WHERE tenant_id = %s AND id = %s", (str(tid), str(d[0])))
                    st = draft_state(cur, tid, one(cur))
                    latest = {"id": str(d[0]), "version": st["version"], "status": st["status"], "message_sha256": st["message_sha256"],
                              "handoff": {k: st["handoff"][k] for k in ("outcome", "opened_count", "system_send")}}
                delivery = job_delivery(cur, tid, jid)
                c = queue_rules.classify(r, latest, delivery)
                cur.execute(LAST_ACTIVITY, (str(tid), str(jid)))
                last = cur.fetchone()[0]
                events = queue_events(cur, tid, jid, c["exception"]["document"], d[0] if d else None, last)
                age_days, since, basis = queue_rules.age(c["exception"]["code"], events, now)
                cur.execute("SELECT mda.member_name(%s, %s)", (str(tid), str(owner)))
                oname = cur.fetchone()[0]
                tkey = r["template"]["key"] if r else None
                exc = c["exception"]
                fname = None                                                 # the exception document's own file: the card shows its values
                if exc["document"]:
                    cur.execute("SELECT filename FROM mda.uploads WHERE tenant_id = %s AND id = %s", (str(tid), str(exc["document"])))
                    f = cur.fetchone(); fname = f[0] if f else None
                item = next((i for i in r["items"] if i["key"] == exc["item"]), None) if r and exc["item"] else None
                out.append({"id": str(jid), "title": title, "client_id": str(cid), "client": cname, "status": status,
                            "period_start": ps.isoformat(), "period_end": pe.isoformat(), "period_text": r["period"]["text"] if r else None,
                            "template": {"key": tkey, "title": r["template"]["title"]} if r else None,
                            "due_date": queue_rules.vat_due(pe).isoformat() if tkey and tkey.startswith("vat") else None,
                            "due_rule": "VAT due (derived: period end + 1 month + 7 days)" if tkey and tkey.startswith("vat") else None,
                            "last_activity": last.isoformat(), "age_days": age_days, "age_since": since.isoformat() if since else None, "age_basis": basis,
                            "owner": {"id": str(owner), "name": oname, "initials": queue_rules.initials(oname)},
                            "summary": r["summary"] if r else None, "checklist_version": req_store.inputs_sha256(inp) if r else None,
                            "lane": c["lane"], "group": c["group"], "tone": c["tone"],
                            "exception": {**exc, "filename": fname, "item_label": item["label"] if item else None, "explanation": item["explanation"] if item else None},
                            "missing": [{"key": i["key"], "label": i["label"]} for i in r["items"] if i["state"] == "missing"] if r else [],
                            "latest_draft": latest, "delivery": delivery})
        out.sort(key=queue_rules.sort_key)
        counts = {g: sum(1 for x in out if x["group"] == g) for g in queue_rules.GROUPS}
        return {"items": out, "counts": counts, "lanes": list(queue_rules.LANES), "read_only": True, "truncated": truncated, "max_jobs": QUEUE_MAX,
                "note": "Computed on request from the checklist, drafts and hand-offs; nothing here is stored. Due dates are derived for VAT jobs only."}

    @app.get("/v1/tenants/{tid}/drafts/{did}/proof-chain")
    def proof_chain(tid: uuid.UUID, did: uuid.UUID, p: Principal = Depends(auth)):
        """READ-ONLY (M9). The four steps of one exact message: drafted (from which checklist), approved (who, when, fingerprint), opened in Gmail or
        a mail app (who, when, how often), reported sent (what staff said). Opening is not sending; a report is a person's word, not a receipt."""
        with tenant(p, tid) as cur:
            d = load_draft(cur, tid, did)
            st = draft_state(cur, tid, d)
            def name(uid):
                cur.execute("SELECT coalesce(mda.member_name(%s, %s), 'a member')", (str(tid), str(uid)))
                return cur.fetchone()[0]
            dec = st["decision"]
            steps = [{"step": "draft", "done": True, "at": d["created_at"].isoformat(), "by": name(d["created_by"]), "version": d["version"],
                      "checklist_version": d["checklist_version"], "items": [i["key"] for i in d["items"]], "origin": d["origin"]}]
            approved = bool(dec and dec["action"] == "approve")
            steps.append({"step": "approved", "done": approved, "valid": st["status"] == "approved",
                          "at": dec["created_at"].isoformat() if approved else None, "by": name(dec["created_by"]) if approved else None,
                          "message_sha256": dec["message_sha256"] if approved else None, "stale_reasons": st["stale_reasons"], "stale_text": st["stale_text"],
                          "rejected": bool(dec and dec["action"] == "reject")})
            opened = []
            if approved:
                cur.execute("""SELECT kind, created_at, created_by FROM mda.draft_handoffs WHERE tenant_id = %s AND decision_id = %s ORDER BY created_at""",
                            (str(tid), str(dec["id"])))
                opened = [{"kind": k, "at": a.isoformat(), "by": name(b)} for k, a, b in cur.fetchall()]
            steps.append({"step": "opened", "done": bool(opened), "first": opened[0] if opened else None, "latest": opened[-1] if opened else None,
                          "count": len(opened), "by_kind": st["handoff"]["opened"]})
            reports = st["handoff"]["reports"]
            sent = [r_ for r_ in reports if r_["kind"] in ("sent_unchanged", "sent_changed")]
            steps.append({"step": "reported_sent", "done": bool(sent), "reports": reports, "outcome": st["handoff"]["outcome"]})
        return {"draft_id": str(did), "job_id": str(d["job_id"]), "status": st["status"], "steps": steps, "sent_by_system": False,
                "note": "Opening Gmail is not proof of sending. Reported sent is an explicit user report, not a delivery receipt."}

    # ---------------------------------------------------------------- send intents (M7): only through the loopback test transport; off by default
    INTENT_COLS = "id, job_id, draft_id, decision_id, recipient, message_sha256, transport, state, reason, provider_message_id, attempts, created_at, created_by, updated_at"
    STATE_WORDS = {"queued": "Waiting to be handed to the test transport", "dispatching": "Being handed to the test transport", "accepted": "Accepted by the test transport (not proof of delivery)",
                   "delivered": "The test transport reports it delivered (not proof it was read)", "bounced": "Bounced: not delivered. The chase failed and will not be retried; check the address and make a new chase",
                   "failed": "Failed: a person needs to look", "unknown": "Outcome unknown: being reconciled, it will not be sent again blindly", "cancelled": "Cancelled before sending"}

    def present_intent(r):
        return {**r, "state_text": STATE_WORDS[r["state"]], "real_email_sent": False, "chase_failed": r["state"] == "bounced",
                "note": "Only the loopback test transport exists: no real message is ever sent by this system."}

    @app.post("/v1/tenants/{tid}/drafts/{did}/send-intents")
    def create_send_intent(tid: uuid.UUID, did: uuid.UUID, body: SendIntentBody, response: Response, p: Principal = Depends(auth)):
        try: m = sending.mode(os.environ)
        except sending.TransportError: m = "off"
        if m == "off": raise HTTPException(409, detail={"error": "sending_disabled", "message": "Sending is off. Export the approved message and send it yourself."})
        with tenant(p, tid, "write") as cur:
            d = load_draft(cur, tid, did)
            cur.execute("SELECT 1 FROM mda.job_checklists WHERE tenant_id = %s AND job_id = %s FOR UPDATE", (str(tid), str(d["job_id"])))
            st = draft_state(cur, tid, d)
            dec = st["decision"]
            if dec is not None:
                cur.execute(f"SELECT {INTENT_COLS} FROM mda.send_intents WHERE tenant_id = %s AND decision_id = %s", (str(tid), str(dec["id"])))
                existing = one(cur)
                if existing: response.status_code = 200; return present_intent(existing)          # a double click is the same intent
            if st["status"] != "approved":
                raise HTTPException(409, detail={"error": "not_sendable", "status": st["status"], "reasons": st["stale_reasons"], "message": " ".join(st["stale_text"]) or "Approve the latest draft first."})
            if body.message_sha256 != d["message_sha256"] or body.checklist_version != d["checklist_version"]:
                raise HTTPException(409, detail={"error": "message_changed", "message": "This is not the message you approved. Reload the draft."})
            if st["handoff"]["opened_count"]:
                raise HTTPException(409, detail={"error": "handed_off", "message": "This approval was handed to a person to send from their own mailbox. A system send would make a second message."})
            cur.execute("SELECT 1 FROM mda.send_allowlist WHERE tenant_id = %s AND address = lower(%s) AND revoked_at IS NULL", (str(tid), d["recipient"]))
            if cur.fetchone() is None: raise HTTPException(409, detail={"error": "not_allowlisted", "message": "This address is not on the practice's send allowlist (test transport only)."})
            cur.execute(f"""INSERT INTO mda.send_intents (tenant_id, job_id, draft_id, decision_id, recipient, message_sha256, transport) VALUES (%s, %s, %s, %s, %s, %s, 'fake')
                            ON CONFLICT (tenant_id, decision_id) DO NOTHING RETURNING {INTENT_COLS}""", (str(tid), str(d["job_id"]), str(did), str(dec["id"]), d["recipient"], d["message_sha256"]))
            r = one(cur)
            if r is None:
                cur.execute(f"SELECT {INTENT_COLS} FROM mda.send_intents WHERE tenant_id = %s AND decision_id = %s", (str(tid), str(dec["id"])))
                response.status_code = 200; return present_intent(one(cur))
            response.status_code = 201
            return present_intent(r)

    @app.get("/v1/tenants/{tid}/send-intents/{iid}")
    def get_send_intent(tid: uuid.UUID, iid: uuid.UUID, p: Principal = Depends(auth)):
        with tenant(p, tid) as cur:
            cur.execute(f"SELECT {INTENT_COLS} FROM mda.send_intents WHERE tenant_id = %s AND id = %s", (str(tid), str(iid)))
            r = one(cur)
            if r is None: raise err(404, "not_found")
            cur.execute("SELECT provider_event_id, event_type, occurred_at, applied, received_at FROM mda.send_events WHERE tenant_id = %s AND intent_id = %s ORDER BY received_at", (str(tid), str(iid)))
            return {**present_intent(r), "events": rows(cur)}

    @app.get("/v1/tenants/{tid}/jobs/{jid}/send-intents")
    def list_send_intents(tid: uuid.UUID, jid: uuid.UUID, p: Principal = Depends(auth)):
        with tenant(p, tid) as cur:
            cur.execute("SELECT 1 FROM mda.jobs WHERE tenant_id = %s AND id = %s", (str(tid), str(jid)))
            if cur.fetchone() is None: raise err(404, "not_found")
            cur.execute(f"SELECT {INTENT_COLS} FROM mda.send_intents WHERE tenant_id = %s AND job_id = %s ORDER BY created_at DESC", (str(tid), str(jid)))
            return {"items": [present_intent(r) for r in rows(cur)], "send_mode": os.environ.get("MDA_SEND_MODE", "off")}

    @app.get("/v1/tenants/{tid}/send-allowlist")
    def list_allowlist(tid: uuid.UUID, p: Principal = Depends(auth)):
        with tenant(p, tid) as cur:
            cur.execute("SELECT id, address, reason, revoked_at, created_at, created_by FROM mda.send_allowlist WHERE tenant_id = %s ORDER BY created_at", (str(tid),))
            return {"items": rows(cur)}

    @app.post("/v1/tenants/{tid}/send-allowlist", status_code=201)
    def add_allowlist(tid: uuid.UUID, body: AllowlistBody, p: Principal = Depends(auth)):
        with tenant(p, tid, "admin") as cur:
            cur.execute("INSERT INTO mda.send_allowlist (tenant_id, address, reason) VALUES (%s, %s, %s) RETURNING id, address, reason, revoked_at, created_at", (str(tid), body.address, body.reason))
            return one(cur)

    @app.post("/v1/tenants/{tid}/send-allowlist/{aid}/revoke")
    def revoke_allowlist(tid: uuid.UUID, aid: uuid.UUID, p: Principal = Depends(auth)):
        with tenant(p, tid, "admin") as cur:
            cur.execute("UPDATE mda.send_allowlist SET revoked_at = now() WHERE tenant_id = %s AND id = %s AND revoked_at IS NULL RETURNING id, address, revoked_at", (str(tid), str(aid)))
            r = one(cur)
        if r is None: raise err(404, "not_found")
        return r

    @app.post("/v1/webhooks/mail")
    async def mail_webhook(request: Request):
        """A provider event. Authenticated by HMAC-SHA256 over '<timestamp>.<body>' with MDA_MAIL_WEBHOOK_SECRET (never logged), within 5 minutes.
        Recorded once per event id; it can only move a status forward."""
        secret = os.environ.get("MDA_MAIL_WEBHOOK_SECRET", "")
        raw = await request.body()
        if not secret or len(raw) > 16384: raise err(401, "unauthorized")
        ts, sig = request.headers.get("x-mail-timestamp", ""), request.headers.get("x-mail-signature", "")
        try: age = abs(time.time() - int(ts))
        except ValueError: raise err(401, "unauthorized")
        good = hmac.new(secret.encode(), ts.encode() + b"." + raw, hashlib.sha256).hexdigest()
        if age > 300 or not hmac.compare_digest(good, sig): raise err(401, "unauthorized")
        try:
            ev = json.loads(raw); eid, kind, mid = str(ev["id"]), str(ev["type"]), str(ev["message_id"])
            at = dt.datetime.fromisoformat(str(ev["occurred_at"]).replace("Z", "+00:00"))
        except (ValueError, KeyError, TypeError): raise err(422, "invalid_request")
        if kind not in ("delivered", "bounced", "failed") or not (1 <= len(eid) <= 200) or not (1 <= len(mid) <= 200): raise err(422, "invalid_request")
        def record():
            with db.webhook() as cur:
                cur.execute("SELECT mda.record_send_event(%s, %s, %s, %s, %s)", (mid, eid, kind, at, hashlib.sha256(raw).hexdigest()))
                return cur.fetchone()[0]
        outcome = await run_in_threadpool(record)
        return {"outcome": outcome}

    # ---------------------------------------------------------------- administration
    @app.get("/v1/tenants/{tid}/members")
    def members(tid: uuid.UUID, p: Principal = Depends(auth)):
        with tenant(p, tid, "admin") as cur:
            cur.execute("""SELECT m.id AS membership_id, m.user_id, u.email, u.display_name, m.role, m.created_at, m.revoked_at FROM mda.memberships m
                           JOIN mda.users u ON u.id = m.user_id WHERE m.tenant_id = %s ORDER BY m.revoked_at NULLS FIRST, lower(u.email)""", (str(tid),))
            return {"items": rows(cur)}

    @app.post("/v1/tenants/{tid}/members/{mid}/revoke")
    def revoke_member(tid: uuid.UUID, mid: uuid.UUID, p: Principal = Depends(auth)):
        with tenant(p, tid, "admin") as cur:
            cur.execute("UPDATE mda.memberships SET revoked_at = now() WHERE tenant_id = %s AND id = %s AND revoked_at IS NULL RETURNING id, revoked_at", (str(tid), str(mid)))
            r = one(cur)
        if r is None: raise err(404, "not_found")
        return r

    @app.get("/v1/tenants/{tid}/audit")
    def audit(tid: uuid.UUID, pg=Depends(page), p: Principal = Depends(auth)):
        with tenant(p, tid, "admin") as cur:
            cur.execute("SELECT id, occurred_at, actor_id, action, entity_type, entity_id, detail FROM mda.audit_events WHERE tenant_id = %s ORDER BY id DESC LIMIT %s OFFSET %s", (str(tid), pg[0], pg[1]))
            return {"items": rows(cur)}

    return app


def app_from_env():
    """Entry point for `uvicorn --factory api.app:app_from_env`. Fails at startup, loudly, on any configuration problem."""
    from .auth import HttpJwks, StaticJwks
    from mdb.store import LocalObjectStore
    import httpx
    s = Settings.from_env()
    jwks = StaticJwks.from_file(s.jwks_file) if s.jwks_file else HttpJwks(s.jwks_url, httpx.Client())
    return create_app(s, TokenVerifier(jwks, s.jwt_issuer, s.jwt_audience), Database(s), LocalObjectStore(s.store_dir), QuarantineWriter(LocalObjectStore(s.quarantine_dir)))
