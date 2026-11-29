-- 0006 client upload links and previews (M3b).
-- A client opens /u/<token> without signing in. The API connects as mda_authenticator and does SET LOCAL ROLE mda_link, a role with NO table
-- privileges: it can only call the definer functions below (owned by mda_linkdef), which check the link (hash of the token, expiry, revocation, the
-- optional access code with its 5-try lockout, the file caps) and record uploads into the M3a intake (quarantine, scan, sandbox, state machine).
-- Tokens and access codes are stored only as SHA-256 hashes. Previews are pictures the worker rendered in the sandbox; staff view them, audited.
DO $$
DECLARE r text;
BEGIN
  FOREACH r IN ARRAY ARRAY['mda_link','mda_linkdef'] LOOP
    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = r) THEN
      RAISE EXCEPTION 'role % does not exist: run "python -m mdb.roles provision" before migrating', r;
    END IF;
    IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = r AND (rolsuper OR rolbypassrls OR rolcreaterole OR rolcreatedb OR rolcanlogin)) THEN
      RAISE EXCEPTION 'role % must be NOLOGIN with no superuser/bypassrls/createrole/createdb: refusing to migrate', r;
    END IF;
  END LOOP;
END $$;
GRANT USAGE ON SCHEMA mda TO mda_link, mda_linkdef;

-- ---------------------------------------------------------------- the principal client uploads are attributed to (a service user nobody can sign in as)
CREATE POLICY users_owner_bootstrap_link ON mda.users FOR INSERT TO mda_owner
  WITH CHECK (id = '00000000-0000-4000-8000-000000000003' AND kind = 'service');
SELECT set_config('app.actor_id', '00000000-0000-4000-8000-000000000001', true);
DO $$ BEGIN
  INSERT INTO mda.users (id, kind, display_name) VALUES ('00000000-0000-4000-8000-000000000003', 'service', 'Client via upload link');
EXCEPTION WHEN unique_violation THEN NULL;
END $$;

-- ---------------------------------------------------------------- upload links
CREATE TABLE mda.upload_links (
  id              uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  tenant_id       uuid NOT NULL REFERENCES mda.tenants(id),
  job_id          uuid NOT NULL,
  token_hash      bytea NOT NULL UNIQUE CHECK (length(token_hash) = 32),       -- sha256 of a 256-bit random token; the token itself is never stored
  expires_at      timestamptz NOT NULL,
  max_files       integer NOT NULL CHECK (max_files BETWEEN 1 AND 20),
  files_received  integer NOT NULL DEFAULT 0 CHECK (files_received >= 0),
  code_salt       bytea CHECK (code_salt IS NULL OR length(code_salt) = 16),
  code_hash       bytea CHECK (code_hash IS NULL OR length(code_hash) = 32),     -- sha256(salt || code); NULL when the link needs no access code
  failed_attempts integer NOT NULL DEFAULT 0 CHECK (failed_attempts BETWEEN 0 AND 5),
  locked_at       timestamptz,
  revoked_at      timestamptz,
  revoked_by      uuid REFERENCES mda.users(id),
  last_used_at    timestamptz,
  created_at timestamptz NOT NULL, created_by uuid NOT NULL REFERENCES mda.users(id),
  updated_at timestamptz NOT NULL, updated_by uuid NOT NULL REFERENCES mda.users(id),
  UNIQUE (tenant_id, id),
  FOREIGN KEY (tenant_id, job_id) REFERENCES mda.jobs (tenant_id, id),
  CHECK ((code_salt IS NULL) = (code_hash IS NULL)),
  CHECK ((revoked_at IS NULL) = (revoked_by IS NULL)),
  CHECK (files_received <= max_files),
  CHECK (expires_at > created_at AND expires_at <= created_at + interval '30 days'),
  CHECK ((locked_at IS NULL) = (failed_attempts < 5))
);
CREATE INDEX upload_links_job_idx ON mda.upload_links (tenant_id, job_id);
CREATE FUNCTION mda.upload_link_guard() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE live integer;
BEGIN
  IF TG_OP = 'INSERT' THEN
    IF NEW.revoked_at IS NOT NULL OR NEW.files_received <> 0 OR NEW.failed_attempts <> 0 OR NEW.locked_at IS NOT NULL OR NEW.last_used_at IS NOT NULL THEN
      RAISE EXCEPTION 'a link is created fresh' USING ERRCODE = '42501';
    END IF;
    SELECT count(*) INTO live FROM mda.uploads u WHERE u.tenant_id = NEW.tenant_id AND u.job_id = NEW.job_id AND u.state IN ('quarantined','clean','needs_attention');
    IF NEW.max_files > 20 - live THEN RAISE EXCEPTION 'a link may allow at most the job''s remaining capacity (% files)', 20 - live USING ERRCODE = '54000'; END IF;
    RETURN NEW;
  END IF;
  IF OLD.revoked_at IS NOT NULL AND NEW.revoked_at IS DISTINCT FROM OLD.revoked_at THEN RAISE EXCEPTION 'a revoked link is final' USING ERRCODE = '42501'; END IF;
  IF NEW.revoked_at IS NOT NULL AND OLD.revoked_at IS NULL THEN NEW.revoked_at := now(); NEW.revoked_by := mda.current_actor_id(); END IF;
  IF NEW.files_received < OLD.files_received OR NEW.failed_attempts < OLD.failed_attempts THEN RAISE EXCEPTION 'link counters never go back' USING ERRCODE = '42501'; END IF;
  IF OLD.locked_at IS NOT NULL AND NEW.locked_at IS DISTINCT FROM OLD.locked_at THEN RAISE EXCEPTION 'a locked link stays locked' USING ERRCODE = '42501'; END IF;
  RETURN NEW;
END $$;
CREATE TRIGGER upload_links_0_no_links_in_production BEFORE INSERT ON mda.upload_links FOR EACH ROW EXECUTE FUNCTION mda.refuse_upload_in_production();
CREATE TRIGGER upload_links_1_guard BEFORE INSERT OR UPDATE ON mda.upload_links FOR EACH ROW EXECUTE FUNCTION mda.upload_link_guard();
CREATE TRIGGER upload_links_stamp BEFORE INSERT OR UPDATE ON mda.upload_links FOR EACH ROW
  EXECUTE FUNCTION mda.stamp_actor('tenant_id','job_id','token_hash','expires_at','max_files','code_salt','code_hash');
CREATE TRIGGER upload_links_no_delete BEFORE DELETE OR TRUNCATE ON mda.upload_links FOR EACH STATEMENT EXECUTE FUNCTION mda.forbid_change();
CREATE TRIGGER upload_links_audit AFTER INSERT OR UPDATE ON mda.upload_links FOR EACH ROW EXECUTE FUNCTION mda.audit_row();
ALTER TABLE mda.upload_links ENABLE ROW LEVEL SECURITY; ALTER TABLE mda.upload_links FORCE ROW LEVEL SECURITY;
CREATE POLICY upload_links_staff_read ON mda.upload_links FOR SELECT TO mda_authenticated USING (tenant_id = mda.current_tenant_id() AND mda.actor_role(tenant_id) IS NOT NULL);
CREATE POLICY upload_links_staff_insert ON mda.upload_links FOR INSERT TO mda_authenticated WITH CHECK (tenant_id = mda.current_tenant_id() AND mda.actor_role(tenant_id) IN ('admin','reviewer'));
CREATE POLICY upload_links_staff_revoke ON mda.upload_links FOR UPDATE TO mda_authenticated
  USING (tenant_id = mda.current_tenant_id() AND mda.actor_role(tenant_id) IN ('admin','reviewer'))
  WITH CHECK (tenant_id = mda.current_tenant_id() AND mda.actor_role(tenant_id) IN ('admin','reviewer'));
CREATE POLICY upload_links_service_read ON mda.upload_links FOR SELECT TO mda_service USING (tenant_id = mda.current_tenant_id() AND mda.actor_is_service());
-- staff never read the token or code hashes back
GRANT SELECT (id, tenant_id, job_id, expires_at, max_files, files_received, failed_attempts, locked_at, revoked_at, revoked_by, last_used_at, created_at, created_by, updated_at, updated_by)
  ON mda.upload_links TO mda_authenticated, mda_service;
GRANT INSERT (id, tenant_id, job_id, token_hash, expires_at, max_files, code_salt, code_hash) ON mda.upload_links TO mda_authenticated;
GRANT UPDATE (revoked_at) ON mda.upload_links TO mda_authenticated;

-- browser sessions after a correct access code (a random value in an HttpOnly cookie; only its hash is stored)
CREATE TABLE mda.link_sessions (
  session_hash bytea PRIMARY KEY CHECK (length(session_hash) = 32),
  tenant_id    uuid NOT NULL,
  link_id      uuid NOT NULL,
  created_at   timestamptz NOT NULL DEFAULT now(),
  expires_at   timestamptz NOT NULL,
  FOREIGN KEY (tenant_id, link_id) REFERENCES mda.upload_links (tenant_id, id),
  CHECK (expires_at > created_at AND expires_at <= created_at + interval '2 hours')
);
CREATE TRIGGER link_sessions_no_delete BEFORE DELETE OR TRUNCATE OR UPDATE ON mda.link_sessions FOR EACH STATEMENT EXECUTE FUNCTION mda.forbid_change();
ALTER TABLE mda.link_sessions ENABLE ROW LEVEL SECURITY; ALTER TABLE mda.link_sessions FORCE ROW LEVEL SECURITY;

-- ---------------------------------------------------------------- uploads: which link a file came by; preview outcome
ALTER TABLE mda.uploads ADD COLUMN upload_link_id uuid;
ALTER TABLE mda.uploads ADD CONSTRAINT uploads_link_fk FOREIGN KEY (tenant_id, upload_link_id) REFERENCES mda.upload_links (tenant_id, id);
ALTER TABLE mda.uploads ADD COLUMN preview_status text CHECK (preview_status IS NULL OR preview_status IN ('ready','unavailable'));
ALTER TABLE mda.uploads ADD COLUMN preview_pages integer CHECK (preview_pages IS NULL OR preview_pages BETWEEN 1 AND 20);
ALTER TABLE mda.uploads ADD COLUMN preview_reason text CHECK (preview_reason IS NULL OR preview_reason ~ '^[a-z_]{3,40}$');
ALTER TABLE mda.uploads ADD CONSTRAINT uploads_preview_consistent CHECK (
  (preview_status IS NULL AND preview_pages IS NULL AND preview_reason IS NULL)
  OR (preview_status = 'ready' AND preview_pages IS NOT NULL AND preview_reason IS NULL AND state = 'clean')
  OR (preview_status = 'unavailable' AND preview_pages IS NULL AND preview_reason IS NOT NULL AND state = 'clean'));
CREATE INDEX uploads_link_idx ON mda.uploads (tenant_id, upload_link_id) WHERE upload_link_id IS NOT NULL;
-- the state machine: a new upload also carries no preview; upload_link_id may be set at creation only (and is then immutable, below)
CREATE OR REPLACE FUNCTION mda.upload_transition() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE o_job uuid;
BEGIN
  IF TG_OP = 'INSERT' THEN
    IF NEW.state <> 'quarantined' OR NEW.reason IS NOT NULL OR NEW.detected_type IS NOT NULL OR NEW.scan_engine IS NOT NULL OR NEW.released_object_id IS NOT NULL
       OR NEW.duplicate_of IS NOT NULL OR NEW.pages IS NOT NULL OR NEW.formula_cells IS NOT NULL OR NEW.scan_signature IS NOT NULL OR NEW.decided_at IS NOT NULL
       OR NEW.preview_status IS NOT NULL OR NEW.preview_pages IS NOT NULL OR NEW.preview_reason IS NOT NULL THEN
      RAISE EXCEPTION 'an upload is created quarantined, with no decision' USING ERRCODE = '42501';
    END IF;
    RETURN NEW;
  END IF;
  IF NEW.upload_link_id IS DISTINCT FROM OLD.upload_link_id THEN RAISE EXCEPTION 'column uploads.upload_link_id is immutable' USING ERRCODE = '42501'; END IF;
  IF OLD.state IN ('clean','rejected','duplicate') THEN
    RAISE EXCEPTION 'upload % is final (%): it cannot change', OLD.id, OLD.state USING ERRCODE = '42501';
  END IF;
  IF NOT ((OLD.state = 'quarantined' AND NEW.state IN ('clean','rejected','duplicate','needs_attention'))
       OR (OLD.state = 'needs_attention' AND NEW.state IN ('quarantined','rejected'))) THEN
    RAISE EXCEPTION 'upload transition % -> % is not allowed', OLD.state, NEW.state USING ERRCODE = '42501';
  END IF;
  IF NEW.state = 'clean' THEN
    SELECT o.job_id INTO o_job FROM mda.storage_objects o WHERE o.tenant_id = NEW.tenant_id AND o.id = NEW.released_object_id;
    IF o_job IS DISTINCT FROM NEW.job_id THEN RAISE EXCEPTION 'a clean upload must be released into its own job' USING ERRCODE = '42501'; END IF;
  END IF;
  NEW.decided_at := CASE WHEN NEW.state = 'quarantined' THEN NULL ELSE now() END;
  RETURN NEW;
END $$;
GRANT UPDATE (preview_status, preview_pages, preview_reason) ON mda.uploads TO mda_service;

-- ---------------------------------------------------------------- previews: pictures (PNG) or neutralised rows (CSV) the worker rendered in the sandbox
CREATE TABLE mda.document_previews (
  id         uuid PRIMARY KEY,
  tenant_id  uuid NOT NULL REFERENCES mda.tenants(id),
  upload_id  uuid NOT NULL,
  page       integer NOT NULL CHECK (page BETWEEN 1 AND 20),
  kind       text NOT NULL CHECK (kind IN ('png','rows')),
  object_key text NOT NULL UNIQUE,
  width      integer CHECK (width IS NULL OR width BETWEEN 1 AND 1600),
  height     integer CHECK (height IS NULL OR height BETWEEN 1 AND 1600),
  size_bytes bigint NOT NULL CHECK (size_bytes BETWEEN 1 AND 20971520),
  sha256     text NOT NULL CHECK (sha256 ~ '^[0-9a-f]{64}$'),
  created_at timestamptz NOT NULL, created_by uuid NOT NULL REFERENCES mda.users(id),
  updated_at timestamptz NOT NULL, updated_by uuid NOT NULL REFERENCES mda.users(id),
  CHECK (object_key = tenant_id::text || '/' || id::text),
  CHECK ((kind = 'png') = (width IS NOT NULL AND height IS NOT NULL)),
  UNIQUE (tenant_id, id),
  UNIQUE (tenant_id, upload_id, page),
  FOREIGN KEY (tenant_id, upload_id) REFERENCES mda.uploads (tenant_id, id)
);
CREATE TRIGGER document_previews_stamp BEFORE INSERT OR UPDATE ON mda.document_previews FOR EACH ROW EXECUTE FUNCTION mda.stamp_actor('tenant_id','upload_id','page','object_key');
CREATE TRIGGER document_previews_immutable BEFORE UPDATE OR DELETE OR TRUNCATE ON mda.document_previews FOR EACH STATEMENT EXECUTE FUNCTION mda.forbid_change();
ALTER TABLE mda.document_previews ENABLE ROW LEVEL SECURITY; ALTER TABLE mda.document_previews FORCE ROW LEVEL SECURITY;
CREATE POLICY document_previews_staff_read ON mda.document_previews FOR SELECT TO mda_authenticated USING (tenant_id = mda.current_tenant_id() AND mda.actor_role(tenant_id) IS NOT NULL);
CREATE POLICY document_previews_service_read ON mda.document_previews FOR SELECT TO mda_service USING (tenant_id = mda.current_tenant_id() AND mda.actor_is_service());
CREATE POLICY document_previews_service_insert ON mda.document_previews FOR INSERT TO mda_service WITH CHECK (tenant_id = mda.current_tenant_id() AND mda.actor_is_service());
GRANT SELECT ON mda.document_previews TO mda_authenticated, mda_service;
GRANT INSERT ON mda.document_previews TO mda_service;

-- viewing a preview is audited like a download (fixed shape; the preview must exist in the caller's tenant)
GRANT SELECT (tenant_id, upload_id, page) ON mda.document_previews TO mda_audit;
CREATE POLICY document_previews_audit_read ON mda.document_previews FOR SELECT TO mda_audit USING (true);
CREATE FUNCTION mda.audit_preview(p_upload uuid, p_page integer) RETURNS bigint
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, mda AS $$
DECLARE tid uuid := mda.current_tenant_id(); id bigint;
BEGIN
  IF mda.current_actor_id() IS NULL THEN RAISE EXCEPTION 'audit event rejected: no actor' USING ERRCODE = '42501'; END IF;
  IF tid IS NULL OR mda.actor_role(tid) IS NULL THEN RAISE EXCEPTION 'audit event rejected: actor has no standing in this tenant' USING ERRCODE = '42501'; END IF;
  IF NOT EXISTS (SELECT 1 FROM mda.document_previews p WHERE p.tenant_id = tid AND p.upload_id = p_upload AND p.page = p_page) THEN
    RAISE EXCEPTION 'audit event rejected: no such preview in this tenant' USING ERRCODE = '42501';
  END IF;
  INSERT INTO mda.audit_events (tenant_id, actor_id, action, entity_type, entity_id, detail, source)
  VALUES (tid, mda.current_actor_id(), 'object.preview', 'uploads', p_upload, jsonb_build_object('page', p_page), 'api') RETURNING audit_events.id INTO id;
  RETURN id;
END $$;
GRANT EXECUTE ON FUNCTION mda.audit_preview(uuid, integer) TO mda_authenticated;
GRANT CREATE ON SCHEMA mda TO mda_audit;
ALTER FUNCTION mda.audit_preview(uuid, integer) OWNER TO mda_audit;
REVOKE CREATE ON SCHEMA mda FROM mda_audit;

-- ---------------------------------------------------------------- what mda_linkdef (the link functions' owner) may touch, and nothing more
GRANT SELECT ON mda.deployment TO mda_linkdef;
CREATE POLICY deployment_read_linkdef ON mda.deployment FOR SELECT TO mda_linkdef USING (true);
GRANT SELECT (id, name) ON mda.tenants TO mda_linkdef;
CREATE POLICY tenants_linkdef_read ON mda.tenants FOR SELECT TO mda_linkdef USING (id = mda.current_tenant_id());
GRANT SELECT (id, tenant_id, period_start, period_end) ON mda.jobs TO mda_linkdef;
CREATE POLICY jobs_linkdef_read ON mda.jobs FOR SELECT TO mda_linkdef USING (tenant_id = mda.current_tenant_id());
GRANT SELECT, UPDATE (files_received, failed_attempts, locked_at, last_used_at) ON mda.upload_links TO mda_linkdef;
CREATE POLICY upload_links_linkdef_read ON mda.upload_links FOR SELECT TO mda_linkdef USING (true);
CREATE POLICY upload_links_linkdef_update ON mda.upload_links FOR UPDATE TO mda_linkdef USING (true) WITH CHECK (true);
GRANT SELECT, INSERT ON mda.link_sessions TO mda_linkdef;
CREATE POLICY link_sessions_linkdef_read ON mda.link_sessions FOR SELECT TO mda_linkdef USING (true);
CREATE POLICY link_sessions_linkdef_insert ON mda.link_sessions FOR INSERT TO mda_linkdef WITH CHECK (true);
GRANT SELECT (id, tenant_id, job_id, sha256, state, reason, filename, created_at, upload_link_id) ON mda.uploads TO mda_linkdef;
GRANT INSERT (id, tenant_id, job_id, filename, declared_content_type, size_bytes, sha256, quarantine_key, upload_link_id) ON mda.uploads TO mda_linkdef;
CREATE POLICY uploads_linkdef_read ON mda.uploads FOR SELECT TO mda_linkdef USING (tenant_id = mda.current_tenant_id());
CREATE POLICY uploads_linkdef_insert ON mda.uploads FOR INSERT TO mda_linkdef WITH CHECK (tenant_id = mda.current_tenant_id() AND upload_link_id IS NOT NULL);
GRANT EXECUTE ON FUNCTION mda.current_actor_id(), mda.current_tenant_id(), mda.current_environment() TO mda_linkdef;

-- Resolve a link for the CLIENT. Every answer that is not 'ok' carries no data. 'invalid' covers unknown, expired and revoked alike.
-- On 'ok' or 'needs_code' it scopes the transaction to the link's tenant and signs it as the link principal (transaction-local settings).
CREATE FUNCTION mda.link_resolve(p_token_hash bytea, p_session_hash bytea, p_lock boolean DEFAULT false) RETURNS mda.upload_links
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, mda AS $$
DECLARE l mda.upload_links;
BEGIN
  IF p_lock THEN SELECT * INTO l FROM mda.upload_links WHERE token_hash = p_token_hash FOR UPDATE;
  ELSE SELECT * INTO l FROM mda.upload_links WHERE token_hash = p_token_hash; END IF;
  IF NOT FOUND OR l.revoked_at IS NOT NULL OR l.expires_at <= now() THEN RETURN NULL; END IF;
  PERFORM set_config('app.tenant_id', l.tenant_id::text, true), set_config('app.actor_id', '00000000-0000-4000-8000-000000000003', true);
  RETURN l;
END $$;

CREATE FUNCTION mda.link_session_ok(l mda.upload_links, p_session_hash bytea) RETURNS boolean
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog, mda AS $$
  SELECT l.code_hash IS NULL OR (p_session_hash IS NOT NULL AND EXISTS (SELECT 1 FROM mda.link_sessions s WHERE s.session_hash = p_session_hash AND s.link_id = l.id AND s.expires_at > now()))
$$;

CREATE FUNCTION mda.link_files_remaining(l mda.upload_links) RETURNS integer
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog, mda AS $$
  SELECT greatest(0, least(l.max_files - l.files_received,
                          20 - (SELECT count(*)::integer FROM mda.uploads u WHERE u.tenant_id = l.tenant_id AND u.job_id = l.job_id AND u.state IN ('quarantined','clean','needs_attention'))))
$$;

CREATE FUNCTION mda.link_view(p_token_hash bytea, p_session_hash bytea)
RETURNS TABLE (status text, practice_name text, period_start date, period_end date, expires_at timestamptz, files_remaining integer)
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, mda AS $$
#variable_conflict use_column
DECLARE l mda.upload_links := mda.link_resolve(p_token_hash, p_session_hash);
BEGIN
  IF l.id IS NULL THEN RETURN QUERY SELECT 'invalid'::text, NULL::text, NULL::date, NULL::date, NULL::timestamptz, NULL::integer; RETURN; END IF;
  IF l.locked_at IS NOT NULL THEN RETURN QUERY SELECT 'locked'::text, NULL::text, NULL::date, NULL::date, NULL::timestamptz, NULL::integer; RETURN; END IF;
  IF NOT mda.link_session_ok(l, p_session_hash) THEN RETURN QUERY SELECT 'needs_code'::text, NULL::text, NULL::date, NULL::date, NULL::timestamptz, NULL::integer; RETURN; END IF;
  RETURN QUERY SELECT 'ok'::text, t.name, j.period_start, j.period_end, l.expires_at, mda.link_files_remaining(l)
    FROM mda.tenants t JOIN mda.jobs j ON j.tenant_id = t.id WHERE t.id = l.tenant_id AND j.id = l.job_id;
END $$;

-- Check an access code. Serialised per link (row lock): ten simultaneous wrong guesses still lock the link at exactly five.
CREATE FUNCTION mda.link_unlock(p_token_hash bytea, p_code text, p_session_hash bytea) RETURNS text
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, mda AS $$
DECLARE l mda.upload_links := mda.link_resolve(p_token_hash, NULL, true);
BEGIN
  IF l.id IS NULL THEN RETURN 'invalid'; END IF;
  IF l.locked_at IS NOT NULL THEN RETURN 'locked'; END IF;
  IF l.code_hash IS NULL THEN RETURN 'ok'; END IF;
  IF p_session_hash IS NULL OR length(p_session_hash) <> 32 OR p_code IS NULL OR length(p_code) > 64 THEN RETURN 'wrong'; END IF;
  IF sha256(l.code_salt || convert_to(upper(btrim(p_code)), 'UTF8')) = l.code_hash THEN
    INSERT INTO mda.link_sessions (session_hash, tenant_id, link_id, expires_at) VALUES (p_session_hash, l.tenant_id, l.id, now() + interval '1 hour');
    RETURN 'ok';
  END IF;
  UPDATE mda.upload_links SET failed_attempts = failed_attempts + 1, locked_at = CASE WHEN failed_attempts + 1 >= 5 THEN now() END WHERE id = l.id;
  RETURN CASE WHEN l.failed_attempts + 1 >= 5 THEN 'locked' ELSE 'wrong' END;
END $$;

-- Record one received file for a link (the caller then writes the bytes to quarantine and commits). Re-checks everything under a row lock, so a link
-- revoked, expired, locked or used up while the body was arriving cannot commit. Same bytes again through the same job: the existing upload.
CREATE FUNCTION mda.link_add_upload(p_token_hash bytea, p_session_hash bytea, p_upload_id uuid, p_filename text, p_declared text, p_size bigint, p_sha256 text)
RETURNS TABLE (upload_id uuid, created boolean, tenant_id uuid)
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, mda AS $$
#variable_conflict use_column
DECLARE l mda.upload_links := mda.link_resolve(p_token_hash, p_session_hash, true); prior uuid;
BEGIN
  IF l.id IS NULL OR l.locked_at IS NOT NULL OR NOT mda.link_session_ok(l, p_session_hash) THEN
    RAISE EXCEPTION 'upload link is not usable' USING ERRCODE = '42501';
  END IF;
  SELECT u.id INTO prior FROM mda.uploads u WHERE u.tenant_id = l.tenant_id AND u.job_id = l.job_id AND u.sha256 = p_sha256;
  IF prior IS NOT NULL THEN RETURN QUERY SELECT prior, false, l.tenant_id; RETURN; END IF;
  IF mda.link_files_remaining(l) < 1 THEN RAISE EXCEPTION 'this link has no files left' USING ERRCODE = '54000'; END IF;
  INSERT INTO mda.uploads (id, tenant_id, job_id, filename, declared_content_type, size_bytes, sha256, quarantine_key, upload_link_id)
  VALUES (p_upload_id, l.tenant_id, l.job_id, p_filename, p_declared, p_size, p_sha256, l.tenant_id::text || '/' || p_upload_id::text, l.id);
  UPDATE mda.upload_links SET files_received = files_received + 1, last_used_at = now() WHERE id = l.id;
  RETURN QUERY SELECT p_upload_id, true, l.tenant_id;
END $$;

-- The files a client sent through THIS link, with their state (never anything else of the job).
CREATE FUNCTION mda.link_status(p_token_hash bytea, p_session_hash bytea)
RETURNS TABLE (upload_id uuid, filename text, state text, reason text, received_at timestamptz)
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, mda AS $$
#variable_conflict use_column
DECLARE l mda.upload_links := mda.link_resolve(p_token_hash, p_session_hash);
BEGIN
  IF l.id IS NULL OR l.locked_at IS NOT NULL OR NOT mda.link_session_ok(l, p_session_hash) THEN RETURN; END IF;
  RETURN QUERY SELECT u.id, u.filename, u.state, u.reason, u.created_at FROM mda.uploads u WHERE u.tenant_id = l.tenant_id AND u.upload_link_id = l.id ORDER BY u.created_at, u.id;
END $$;

GRANT EXECUTE ON FUNCTION mda.link_view(bytea, bytea), mda.link_unlock(bytea, text, bytea), mda.link_add_upload(bytea, bytea, uuid, text, text, bigint, text), mda.link_status(bytea, bytea) TO mda_link;
SET LOCAL ROLE mda_policy;
GRANT EXECUTE ON FUNCTION mda.actor_role(uuid), mda.actor_is_service() TO mda_linkdef;
SET LOCAL ROLE mda_owner;
GRANT CREATE ON SCHEMA mda TO mda_linkdef;
ALTER FUNCTION mda.link_resolve(bytea, bytea, boolean) OWNER TO mda_linkdef;
ALTER FUNCTION mda.link_session_ok(mda.upload_links, bytea) OWNER TO mda_linkdef;
ALTER FUNCTION mda.link_files_remaining(mda.upload_links) OWNER TO mda_linkdef;
ALTER FUNCTION mda.link_view(bytea, bytea) OWNER TO mda_linkdef;
ALTER FUNCTION mda.link_unlock(bytea, text, bytea) OWNER TO mda_linkdef;
ALTER FUNCTION mda.link_add_upload(bytea, bytea, uuid, text, text, bigint, text) OWNER TO mda_linkdef;
ALTER FUNCTION mda.link_status(bytea, bytea) OWNER TO mda_linkdef;
REVOKE CREATE ON SCHEMA mda FROM mda_linkdef;
