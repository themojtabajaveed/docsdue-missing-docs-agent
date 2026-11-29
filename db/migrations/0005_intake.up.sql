-- 0005 intake (M3a): every uploaded file lands in QUARANTINE as an `uploads` row; a durable job processes it (scan, validate in a sandbox) and only then
-- releases a staff-downloadable copy into storage_objects. The database enforces the document state machine, the per-job file limit, the production
-- refusal and the queue; staff can no longer create storage_objects directly (that was the M2 isolation-test path, which bypassed any check).
DO $$
BEGIN
  IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'mda_queue') THEN
    RAISE EXCEPTION 'role mda_queue does not exist: run "python -m mdb.roles provision" before migrating';
  END IF;
  IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'mda_queue' AND (rolsuper OR rolbypassrls OR rolcreaterole OR rolcreatedb OR rolcanlogin)) THEN
    RAISE EXCEPTION 'role mda_queue must be NOLOGIN with no superuser/bypassrls/createrole/createdb: refusing to migrate';
  END IF;
END $$;
GRANT USAGE ON SCHEMA mda TO mda_queue;

-- ---------------------------------------------------------------- the intake worker's identity (a service user, so its writes are attributed to it)
CREATE POLICY users_owner_bootstrap_worker ON mda.users FOR INSERT TO mda_owner
  WITH CHECK (id = '00000000-0000-4000-8000-000000000002' AND kind = 'service');
SELECT set_config('app.actor_id', '00000000-0000-4000-8000-000000000001', true);
DO $$ BEGIN                                                 -- users are never deleted, so after a rollback and re-upgrade the row is already there
  INSERT INTO mda.users (id, kind, display_name) VALUES ('00000000-0000-4000-8000-000000000002', 'service', 'Intake worker');
EXCEPTION WHEN unique_violation THEN NULL;                 -- (ON CONFLICT would need the owner to READ users, which forced RLS denies it)
END $$;

-- ---------------------------------------------------------------- uploads: one row per received file
CREATE TABLE mda.uploads (
  id                    uuid PRIMARY KEY,
  tenant_id             uuid NOT NULL REFERENCES mda.tenants(id),
  job_id                uuid NOT NULL,
  filename              text NOT NULL CHECK (btrim(filename) <> '' AND length(filename) <= 255 AND filename !~ '[[:cntrl:]/\\]'),
  declared_content_type text NOT NULL CHECK (length(declared_content_type) <= 127 AND declared_content_type ~ '^[a-z0-9][a-z0-9!#$&^_.+-]*/[a-z0-9][a-z0-9!#$&^_.+-]*$'),
  size_bytes            bigint NOT NULL CHECK (size_bytes BETWEEN 1 AND 20971520),
  sha256                text NOT NULL CHECK (sha256 ~ '^[0-9a-f]{64}$'),
  quarantine_key        text NOT NULL UNIQUE,
  state                 text NOT NULL DEFAULT 'quarantined' CHECK (state IN ('quarantined','clean','rejected','duplicate','needs_attention')),
  reason                text CHECK (reason IS NULL OR reason ~ '^[a-z_]{3,40}$'),
  detected_type         text CHECK (detected_type IS NULL OR detected_type IN ('pdf','png','jpeg','csv')),
  pages                 integer CHECK (pages IS NULL OR pages BETWEEN 1 AND 20),
  formula_cells         integer CHECK (formula_cells IS NULL OR formula_cells >= 0),
  scan_engine           text CHECK (scan_engine IS NULL OR (length(scan_engine) <= 100 AND scan_engine !~ '[[:cntrl:]]')),
  scan_signature        text CHECK (scan_signature IS NULL OR (length(scan_signature) <= 200 AND scan_signature !~ '[[:cntrl:]]')),
  duplicate_of          uuid,
  released_object_id    uuid,
  decided_at            timestamptz,
  created_at timestamptz NOT NULL, created_by uuid NOT NULL REFERENCES mda.users(id),
  updated_at timestamptz NOT NULL, updated_by uuid NOT NULL REFERENCES mda.users(id),
  CHECK (quarantine_key = tenant_id::text || '/' || id::text),
  UNIQUE (tenant_id, id),
  UNIQUE (tenant_id, job_id, sha256),                     -- the same bytes sent to the same job again is the SAME upload (safe client retries)
  UNIQUE (tenant_id, released_object_id),
  FOREIGN KEY (tenant_id, job_id) REFERENCES mda.jobs (tenant_id, id),
  FOREIGN KEY (tenant_id, duplicate_of) REFERENCES mda.uploads (tenant_id, id),
  FOREIGN KEY (tenant_id, released_object_id) REFERENCES mda.storage_objects (tenant_id, id),
  CHECK (duplicate_of IS DISTINCT FROM id),
  CHECK (state <> 'quarantined'     OR (reason IS NULL AND released_object_id IS NULL AND duplicate_of IS NULL AND decided_at IS NULL)),
  CHECK (state <> 'clean'           OR (reason IS NULL AND released_object_id IS NOT NULL AND detected_type IS NOT NULL AND scan_engine IS NOT NULL AND duplicate_of IS NULL)),
  CHECK (state <> 'rejected'        OR (reason IS NOT NULL AND released_object_id IS NULL)),
  CHECK (state <> 'duplicate'       OR (duplicate_of IS NOT NULL AND released_object_id IS NULL AND reason IS NULL)),
  CHECK (state <> 'needs_attention' OR (reason IS NOT NULL AND released_object_id IS NULL AND duplicate_of IS NULL))
);
CREATE INDEX uploads_job_idx ON mda.uploads (tenant_id, job_id, created_at);
CREATE INDEX uploads_hash_idx ON mda.uploads (tenant_id, sha256);

-- The document state machine. Received files start quarantined; clean/rejected/duplicate are final; needs_attention (the pipeline could not decide, e.g. the
-- scanner stayed unavailable) goes back to quarantined only when an operator retries it, or to rejected.
CREATE FUNCTION mda.upload_transition() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE o_job uuid;
BEGIN
  IF TG_OP = 'INSERT' THEN
    IF NEW.state <> 'quarantined' OR NEW.reason IS NOT NULL OR NEW.detected_type IS NOT NULL OR NEW.scan_engine IS NOT NULL OR NEW.released_object_id IS NOT NULL
       OR NEW.duplicate_of IS NOT NULL OR NEW.pages IS NOT NULL OR NEW.formula_cells IS NOT NULL OR NEW.scan_signature IS NOT NULL OR NEW.decided_at IS NOT NULL THEN
      RAISE EXCEPTION 'an upload is created quarantined, with no decision' USING ERRCODE = '42501';
    END IF;
    RETURN NEW;
  END IF;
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
CREATE TRIGGER uploads_0_no_upload_in_production BEFORE INSERT ON mda.uploads FOR EACH ROW EXECUTE FUNCTION mda.refuse_upload_in_production();
CREATE TRIGGER uploads_1_transition BEFORE INSERT OR UPDATE ON mda.uploads FOR EACH ROW EXECUTE FUNCTION mda.upload_transition();
CREATE TRIGGER uploads_stamp BEFORE INSERT OR UPDATE ON mda.uploads FOR EACH ROW
  EXECUTE FUNCTION mda.stamp_actor('tenant_id','job_id','filename','declared_content_type','size_bytes','sha256','quarantine_key');
CREATE TRIGGER uploads_no_delete BEFORE DELETE OR TRUNCATE ON mda.uploads FOR EACH STATEMENT EXECUTE FUNCTION mda.forbid_change();
CREATE TRIGGER uploads_audit AFTER INSERT OR UPDATE ON mda.uploads FOR EACH ROW EXECUTE FUNCTION mda.audit_row();

-- At most 20 live files per job (brief section 6: 20 files per job submission). Rejected and duplicate files do not count. A per-job advisory lock makes
-- the count exact under concurrent uploads.
CREATE FUNCTION mda.upload_job_limit() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE n integer;
BEGIN
  PERFORM pg_advisory_xact_lock(hashtextextended('mda.upload_job:' || NEW.job_id::text, 0));
  SELECT count(*) INTO n FROM mda.uploads u WHERE u.tenant_id = NEW.tenant_id AND u.job_id = NEW.job_id AND u.state IN ('quarantined','clean','needs_attention');
  IF n >= 20 THEN RAISE EXCEPTION 'a job holds at most 20 files' USING ERRCODE = '54000'; END IF;
  RETURN NEW;
END $$;
CREATE TRIGGER uploads_2_job_limit BEFORE INSERT ON mda.uploads FOR EACH ROW EXECUTE FUNCTION mda.upload_job_limit();

ALTER TABLE mda.uploads ENABLE ROW LEVEL SECURITY; ALTER TABLE mda.uploads FORCE ROW LEVEL SECURITY;
CREATE POLICY uploads_staff_read ON mda.uploads FOR SELECT TO mda_authenticated USING (tenant_id = mda.current_tenant_id() AND mda.actor_role(tenant_id) IS NOT NULL);
CREATE POLICY uploads_staff_insert ON mda.uploads FOR INSERT TO mda_authenticated WITH CHECK (tenant_id = mda.current_tenant_id() AND mda.actor_role(tenant_id) IN ('admin','reviewer'));
CREATE POLICY uploads_service_read ON mda.uploads FOR SELECT TO mda_service USING (tenant_id = mda.current_tenant_id() AND mda.actor_is_service());
CREATE POLICY uploads_service_update ON mda.uploads FOR UPDATE TO mda_service
  USING (tenant_id = mda.current_tenant_id() AND mda.actor_is_service()) WITH CHECK (tenant_id = mda.current_tenant_id() AND mda.actor_is_service());
GRANT SELECT ON mda.uploads TO mda_authenticated, mda_service;
GRANT INSERT (id, tenant_id, job_id, filename, declared_content_type, size_bytes, sha256, quarantine_key) ON mda.uploads TO mda_authenticated;
GRANT UPDATE (state, reason, detected_type, pages, formula_cells, scan_engine, scan_signature, duplicate_of, released_object_id) ON mda.uploads TO mda_service;

-- ---------------------------------------------------------------- intake_jobs: the durable queue (one job per upload, created with the upload in the same transaction)
CREATE TABLE mda.intake_jobs (
  id           uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  tenant_id    uuid NOT NULL REFERENCES mda.tenants(id),
  upload_id    uuid NOT NULL,
  state        text NOT NULL DEFAULT 'queued' CHECK (state IN ('queued','running','done','dead')),
  attempts     integer NOT NULL DEFAULT 0 CHECK (attempts >= 0),
  max_attempts integer NOT NULL DEFAULT 6 CHECK (max_attempts BETWEEN 1 AND 50),
  run_after    timestamptz NOT NULL DEFAULT now(),
  lease_owner  text CHECK (lease_owner IS NULL OR lease_owner ~ '^[A-Za-z0-9._:-]{1,100}$'),
  lease_until  timestamptz,
  last_error   text CHECK (last_error IS NULL OR last_error ~ '^[a-z_]{3,40}$'),
  created_at timestamptz NOT NULL, created_by uuid NOT NULL REFERENCES mda.users(id),
  updated_at timestamptz NOT NULL, updated_by uuid NOT NULL REFERENCES mda.users(id),
  UNIQUE (tenant_id, id),
  UNIQUE (tenant_id, upload_id),
  FOREIGN KEY (tenant_id, upload_id) REFERENCES mda.uploads (tenant_id, id),
  CHECK ((state = 'running') = (lease_owner IS NOT NULL AND lease_until IS NOT NULL))
);
CREATE INDEX intake_jobs_due_idx ON mda.intake_jobs (run_after) WHERE state IN ('queued','running');
CREATE TRIGGER intake_jobs_stamp BEFORE INSERT OR UPDATE ON mda.intake_jobs FOR EACH ROW EXECUTE FUNCTION mda.stamp_actor('tenant_id','upload_id');
CREATE TRIGGER intake_jobs_no_delete BEFORE DELETE OR TRUNCATE ON mda.intake_jobs FOR EACH STATEMENT EXECUTE FUNCTION mda.forbid_change();
ALTER TABLE mda.intake_jobs ENABLE ROW LEVEL SECURITY; ALTER TABLE mda.intake_jobs FORCE ROW LEVEL SECURITY;
-- staff have no access at all: they see an upload's state, not the queue
CREATE POLICY intake_jobs_service_read ON mda.intake_jobs FOR SELECT TO mda_service USING (tenant_id = mda.current_tenant_id() AND mda.actor_is_service());
CREATE POLICY intake_jobs_service_update ON mda.intake_jobs FOR UPDATE TO mda_service
  USING (tenant_id = mda.current_tenant_id() AND mda.actor_is_service()) WITH CHECK (tenant_id = mda.current_tenant_id() AND mda.actor_is_service());
GRANT SELECT ON mda.intake_jobs TO mda_service;
GRANT UPDATE (state, run_after, lease_owner, lease_until, last_error, attempts) ON mda.intake_jobs TO mda_service;
-- the queue definer role: enqueue (as part of any upload insert) and claim across tenants
GRANT SELECT, INSERT, UPDATE ON mda.intake_jobs TO mda_queue;
CREATE POLICY intake_jobs_queue_read   ON mda.intake_jobs FOR SELECT TO mda_queue USING (true);
CREATE POLICY intake_jobs_queue_insert ON mda.intake_jobs FOR INSERT TO mda_queue WITH CHECK (true);
CREATE POLICY intake_jobs_queue_update ON mda.intake_jobs FOR UPDATE TO mda_queue USING (true) WITH CHECK (true);

CREATE FUNCTION mda.enqueue_upload() RETURNS trigger LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, mda AS $$
BEGIN
  INSERT INTO mda.intake_jobs (tenant_id, upload_id) VALUES (NEW.tenant_id, NEW.id) ON CONFLICT (tenant_id, upload_id) DO NOTHING;
  RETURN NULL;
END $$;

-- Claim the next due job from ANY tenant (the worker then works inside that one tenant under row-level security). A job is due when queued and its
-- run_after has passed, or when its lease expired (the worker holding it crashed). SKIP LOCKED: two workers never claim the same job.
CREATE FUNCTION mda.claim_intake_job(p_worker text, p_lease_seconds integer)
RETURNS TABLE (job_id uuid, tenant_id uuid, upload_id uuid, attempts integer, max_attempts integer)
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, mda AS $$
#variable_conflict use_column
DECLARE j mda.intake_jobs;
BEGIN
  IF NOT mda.actor_is_service() THEN RAISE EXCEPTION 'only the internal service may claim intake jobs' USING ERRCODE = '42501'; END IF;
  IF p_lease_seconds IS NULL OR p_lease_seconds NOT BETWEEN 1 AND 3600 THEN RAISE EXCEPTION 'lease must be 1..3600 seconds' USING ERRCODE = '22023'; END IF;
  SELECT * INTO j FROM mda.intake_jobs q
   WHERE (q.state = 'queued' AND q.run_after <= clock_timestamp()) OR (q.state = 'running' AND q.lease_until < clock_timestamp())
   ORDER BY q.run_after, q.id LIMIT 1 FOR UPDATE SKIP LOCKED;
  IF NOT FOUND THEN RETURN; END IF;
  UPDATE mda.intake_jobs q SET state = 'running', lease_owner = p_worker, lease_until = clock_timestamp() + make_interval(secs => p_lease_seconds),
         attempts = q.attempts + 1 WHERE q.id = j.id;
  RETURN QUERY SELECT j.id, j.tenant_id, j.upload_id, j.attempts + 1, j.max_attempts;
END $$;

-- Queue health for the operator, across tenants, with no file names or content: counts per state, the oldest due job and expired leases.
CREATE FUNCTION mda.intake_queue_health()
RETURNS TABLE (state text, jobs bigint, oldest_run_after timestamptz, expired_leases bigint)
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog, mda AS $$
  SELECT q.state, count(*), min(q.run_after), count(*) FILTER (WHERE q.state = 'running' AND q.lease_until < clock_timestamp())
  FROM mda.intake_jobs q WHERE mda.actor_is_service() GROUP BY q.state ORDER BY q.state
$$;
GRANT EXECUTE ON FUNCTION mda.claim_intake_job(text, integer), mda.intake_queue_health() TO mda_service;
GRANT EXECUTE ON FUNCTION mda.enqueue_upload() TO mda_authenticated, mda_service;     -- trigger function: checked at CREATE TRIGGER time only (see 0002)
GRANT EXECUTE ON FUNCTION mda.current_actor_id(), mda.current_tenant_id() TO mda_queue;     -- stamp_actor runs as mda_queue when it enqueues
SET LOCAL ROLE mda_policy;                                   -- only the function's owner can grant it (ownership transfer in 0001)
GRANT EXECUTE ON FUNCTION mda.actor_is_service() TO mda_queue;
SET LOCAL ROLE mda_owner;
GRANT CREATE ON SCHEMA mda TO mda_queue;
ALTER FUNCTION mda.enqueue_upload() OWNER TO mda_queue;
ALTER FUNCTION mda.claim_intake_job(text, integer) OWNER TO mda_queue;
ALTER FUNCTION mda.intake_queue_health() OWNER TO mda_queue;
REVOKE CREATE ON SCHEMA mda FROM mda_queue;
SET LOCAL ROLE mda_queue;
GRANT EXECUTE ON FUNCTION mda.enqueue_upload() TO mda_owner;
SET LOCAL ROLE mda_owner;
CREATE TRIGGER uploads_3_enqueue AFTER INSERT ON mda.uploads FOR EACH ROW EXECUTE FUNCTION mda.enqueue_upload();

-- ---------------------------------------------------------------- released files: only the intake worker (service role) creates them now
DROP POLICY storage_objects_staff_insert ON mda.storage_objects;
REVOKE INSERT ON mda.storage_objects FROM mda_authenticated;
