-- 0007 evidence-backed extraction (M4). When an upload becomes clean, a durable extraction job and a 'pending' result are created in the same
-- transaction. The worker reads the released copy, asks the tenant's APPROVED model configs in order (bounded by calls, time and an atomic budget),
-- checks every reported value against the document's own text and records the outcome. Staff correct or confirm fields through one definer
-- function that checks the version they saw. Nothing here accepts a document against a requirement (that is M5).
DO $$
BEGIN
  IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'mda_review') THEN
    RAISE EXCEPTION 'role mda_review does not exist: run "python -m mdb.roles provision" before migrating';
  END IF;
  IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'mda_review' AND (rolsuper OR rolbypassrls OR rolcreaterole OR rolcreatedb OR rolcanlogin)) THEN
    RAISE EXCEPTION 'role mda_review must be NOLOGIN with no superuser/bypassrls/createrole/createdb: refusing to migrate';
  END IF;
END $$;
GRANT USAGE ON SCHEMA mda TO mda_review;

-- ---------------------------------------------------------------- the extraction worker's identity
CREATE POLICY users_owner_bootstrap_extraction ON mda.users FOR INSERT TO mda_owner
  WITH CHECK (id = '00000000-0000-4000-8000-000000000004' AND kind = 'service');
SELECT set_config('app.actor_id', '00000000-0000-4000-8000-000000000001', true);
DO $$ BEGIN
  INSERT INTO mda.users (id, kind, display_name) VALUES ('00000000-0000-4000-8000-000000000004', 'service', 'Extraction worker');
EXCEPTION WHEN unique_violation THEN NULL;
END $$;

-- ---------------------------------------------------------------- model configs: the deployment's registry of pinned, eval-approved models
-- A config is identified by provider + model + prompt hash + schema version + key: changing any of them is a NEW config, which needs its own eval
-- evidence and approval. A config for REAL documents cannot be created until the security and real-data gate (brief section 6) is passed.
CREATE TABLE mda.model_configs (
  id                 uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  provider           text NOT NULL CHECK (provider IN ('gemini','groq','openai')),
  model_id           text NOT NULL CHECK (model_id ~ '^[a-z0-9][a-z0-9._/-]{1,79}$' AND model_id NOT IN ('auto','latest','default')),
  key_env            text NOT NULL CHECK (key_env ~ '^[A-Z][A-Z0-9_]{2,63}$'),
  supports_pdf       boolean NOT NULL,
  supports_images    boolean NOT NULL,
  prompt_version     text NOT NULL CHECK (prompt_version ~ '^v[0-9]{1,3}$'),
  prompt_sha256      text NOT NULL CHECK (prompt_sha256 ~ '^[0-9a-f]{64}$'),
  schema_version     integer NOT NULL CHECK (schema_version BETWEEN 1 AND 1000),
  purpose            text NOT NULL CHECK (purpose IN ('synthetic','real')),
  status             text NOT NULL DEFAULT 'approved' CHECK (status IN ('approved','retired')),
  eval_run_id        text NOT NULL CHECK (eval_run_id ~ '^[A-Za-z0-9._:-]{3,160}$'),
  eval_report_sha256 text NOT NULL CHECK (eval_report_sha256 ~ '^[0-9a-f]{64}$'),
  test_endpoint      boolean NOT NULL DEFAULT false,         -- the eval ran against a loopback test server: for tests and demos only
  approved_by        text NOT NULL CHECK (btrim(approved_by) <> '' AND length(approved_by) <= 200 AND approved_by !~ '[[:cntrl:]]'),
  retired_at         timestamptz,
  created_at timestamptz NOT NULL, created_by uuid NOT NULL REFERENCES mda.users(id),
  updated_at timestamptz NOT NULL, updated_by uuid NOT NULL REFERENCES mda.users(id),
  UNIQUE (provider, model_id, prompt_sha256, schema_version, key_env),
  CHECK ((status = 'retired') = (retired_at IS NOT NULL))
);
CREATE FUNCTION mda.model_config_guard() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  IF TG_OP = 'INSERT' THEN
    IF NEW.status <> 'approved' OR NEW.retired_at IS NOT NULL THEN RAISE EXCEPTION 'a model config is created approved, with its eval evidence' USING ERRCODE = '42501'; END IF;
    IF NEW.purpose = 'real' THEN
      RAISE EXCEPTION 'a model config for real documents needs the security and real-data gate first (brief section 6)' USING ERRCODE = '42501';
    END IF;
    IF NEW.test_endpoint AND mda.current_environment() = 'production' THEN
      RAISE EXCEPTION 'a config approved on a test endpoint cannot be used in production' USING ERRCODE = '42501';
    END IF;
    RETURN NEW;
  END IF;
  IF OLD.status = 'retired' THEN RAISE EXCEPTION 'a retired model config is final' USING ERRCODE = '42501'; END IF;
  IF NEW.status = 'retired' THEN NEW.retired_at := now(); END IF;
  RETURN NEW;
END $$;
CREATE TRIGGER model_configs_0_guard BEFORE INSERT OR UPDATE ON mda.model_configs FOR EACH ROW EXECUTE FUNCTION mda.model_config_guard();
CREATE TRIGGER model_configs_stamp BEFORE INSERT OR UPDATE ON mda.model_configs FOR EACH ROW
  EXECUTE FUNCTION mda.stamp_actor('provider','model_id','key_env','supports_pdf','supports_images','prompt_version','prompt_sha256','schema_version',
                                   'purpose','eval_run_id','eval_report_sha256','test_endpoint','approved_by');
CREATE TRIGGER model_configs_no_delete BEFORE DELETE OR TRUNCATE ON mda.model_configs FOR EACH STATEMENT EXECUTE FUNCTION mda.forbid_change();
CREATE TRIGGER model_configs_audit AFTER INSERT OR UPDATE ON mda.model_configs FOR EACH ROW EXECUTE FUNCTION mda.audit_row();
ALTER TABLE mda.model_configs ENABLE ROW LEVEL SECURITY; ALTER TABLE mda.model_configs FORCE ROW LEVEL SECURITY;
CREATE POLICY model_configs_staff_read ON mda.model_configs FOR SELECT TO mda_authenticated USING (mda.current_actor_id() IS NOT NULL);
CREATE POLICY model_configs_service_read ON mda.model_configs FOR SELECT TO mda_service USING (mda.actor_is_service());
-- only the operator (the system principal, through python -m extraction.ops) registers, approves and retires configs
CREATE POLICY model_configs_operator_insert ON mda.model_configs FOR INSERT TO mda_service WITH CHECK (mda.current_actor_id() = '00000000-0000-4000-8000-000000000001');
CREATE POLICY model_configs_operator_retire ON mda.model_configs FOR UPDATE TO mda_service
  USING (mda.current_actor_id() = '00000000-0000-4000-8000-000000000001') WITH CHECK (mda.current_actor_id() = '00000000-0000-4000-8000-000000000001');
GRANT SELECT ON mda.model_configs TO mda_authenticated, mda_service;
GRANT INSERT (provider, model_id, key_env, supports_pdf, supports_images, prompt_version, prompt_sha256, schema_version, purpose, eval_run_id,
              eval_report_sha256, test_endpoint, approved_by) ON mda.model_configs TO mda_service;
GRANT UPDATE (status) ON mda.model_configs TO mda_service;

-- ---------------------------------------------------------------- provider blocks: a config that hit its daily quota or failed permanently rests until `until`
CREATE TABLE mda.model_config_blocks (
  id         uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  config_id  uuid NOT NULL REFERENCES mda.model_configs(id),
  reason     text NOT NULL CHECK (reason IN ('quota_exhausted','auth','model_not_found','model_mismatch')),
  until      timestamptz NOT NULL,
  created_at timestamptz NOT NULL, created_by uuid NOT NULL REFERENCES mda.users(id),
  updated_at timestamptz NOT NULL, updated_by uuid NOT NULL REFERENCES mda.users(id),
  CHECK (until > created_at AND until <= created_at + interval '2 days')
);
CREATE INDEX model_config_blocks_idx ON mda.model_config_blocks (config_id, until);
CREATE TRIGGER model_config_blocks_stamp BEFORE INSERT OR UPDATE ON mda.model_config_blocks FOR EACH ROW EXECUTE FUNCTION mda.stamp_actor('config_id','reason','until');
CREATE TRIGGER model_config_blocks_immutable BEFORE UPDATE OR DELETE OR TRUNCATE ON mda.model_config_blocks FOR EACH STATEMENT EXECUTE FUNCTION mda.forbid_change();
ALTER TABLE mda.model_config_blocks ENABLE ROW LEVEL SECURITY; ALTER TABLE mda.model_config_blocks FORCE ROW LEVEL SECURITY;
CREATE POLICY model_config_blocks_service_read ON mda.model_config_blocks FOR SELECT TO mda_service USING (mda.actor_is_service());
CREATE POLICY model_config_blocks_service_insert ON mda.model_config_blocks FOR INSERT TO mda_service WITH CHECK (mda.actor_is_service());
GRANT SELECT, INSERT (config_id, reason, until) ON mda.model_config_blocks TO mda_service;

-- ---------------------------------------------------------------- the tenant's policy: which approved configs, in which order, within which caps
CREATE TABLE mda.tenant_extraction_policy (
  id                       uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  tenant_id                uuid NOT NULL UNIQUE REFERENCES mda.tenants(id),
  config_ids               uuid[] NOT NULL CHECK (cardinality(config_ids) BETWEEN 1 AND 3),
  max_calls_per_document   integer NOT NULL DEFAULT 3 CHECK (max_calls_per_document BETWEEN 1 AND 3),
  max_calls_per_job_day    integer NOT NULL DEFAULT 60 CHECK (max_calls_per_job_day BETWEEN 1 AND 60),
  max_calls_per_tenant_day integer NOT NULL DEFAULT 300 CHECK (max_calls_per_tenant_day BETWEEN 1 AND 300),
  deadline_seconds         integer NOT NULL DEFAULT 90 CHECK (deadline_seconds BETWEEN 10 AND 90),
  version                  integer NOT NULL DEFAULT 1 CHECK (version >= 1),
  created_at timestamptz NOT NULL, created_by uuid NOT NULL REFERENCES mda.users(id),
  updated_at timestamptz NOT NULL, updated_by uuid NOT NULL REFERENCES mda.users(id),
  UNIQUE (tenant_id, id)
);
-- Every listed config must exist, be approved, and be for this tenant's kind of data (synthetic practice: synthetic configs; a real practice could
-- only use real-purpose configs, which cannot exist yet). No config twice. The version moves by exactly one per change (optimistic concurrency).
CREATE FUNCTION mda.extraction_policy_guard() RETURNS trigger LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, mda AS $$
DECLARE synth boolean; c uuid; ok boolean;
BEGIN
  SELECT t.is_synthetic INTO synth FROM mda.tenants t WHERE t.id = NEW.tenant_id;
  IF synth IS NULL THEN RAISE EXCEPTION 'unknown tenant' USING ERRCODE = '42501'; END IF;
  IF (SELECT count(DISTINCT x) FROM unnest(NEW.config_ids) x) <> cardinality(NEW.config_ids) THEN RAISE EXCEPTION 'a config is listed twice' USING ERRCODE = '23514'; END IF;
  FOREACH c IN ARRAY NEW.config_ids LOOP
    SELECT EXISTS (SELECT 1 FROM mda.model_configs m WHERE m.id = c AND m.status = 'approved' AND m.purpose = CASE WHEN synth THEN 'synthetic' ELSE 'real' END) INTO ok;
    IF NOT ok THEN RAISE EXCEPTION 'config % is not an approved config for this practice''s data', c USING ERRCODE = '42501'; END IF;
  END LOOP;
  IF TG_OP = 'INSERT' AND NEW.version <> 1 THEN RAISE EXCEPTION 'a policy starts at version 1' USING ERRCODE = '42501'; END IF;
  IF TG_OP = 'UPDATE' AND NEW.version <> OLD.version + 1 THEN RAISE EXCEPTION 'policy version must move by one' USING ERRCODE = '40001'; END IF;
  RETURN NEW;
END $$;
CREATE TRIGGER tenant_extraction_policy_0_guard BEFORE INSERT OR UPDATE ON mda.tenant_extraction_policy FOR EACH ROW EXECUTE FUNCTION mda.extraction_policy_guard();
CREATE TRIGGER tenant_extraction_policy_stamp BEFORE INSERT OR UPDATE ON mda.tenant_extraction_policy FOR EACH ROW EXECUTE FUNCTION mda.stamp_actor('tenant_id');
CREATE TRIGGER tenant_extraction_policy_no_delete BEFORE DELETE OR TRUNCATE ON mda.tenant_extraction_policy FOR EACH STATEMENT EXECUTE FUNCTION mda.forbid_change();
CREATE TRIGGER tenant_extraction_policy_audit AFTER INSERT OR UPDATE ON mda.tenant_extraction_policy FOR EACH ROW EXECUTE FUNCTION mda.audit_row();
ALTER TABLE mda.tenant_extraction_policy ENABLE ROW LEVEL SECURITY; ALTER TABLE mda.tenant_extraction_policy FORCE ROW LEVEL SECURITY;
CREATE POLICY tenant_extraction_policy_staff_read ON mda.tenant_extraction_policy FOR SELECT TO mda_authenticated USING (tenant_id = mda.current_tenant_id() AND mda.actor_role(tenant_id) IS NOT NULL);
CREATE POLICY tenant_extraction_policy_admin_insert ON mda.tenant_extraction_policy FOR INSERT TO mda_authenticated WITH CHECK (tenant_id = mda.current_tenant_id() AND mda.actor_role(tenant_id) = 'admin');
CREATE POLICY tenant_extraction_policy_admin_update ON mda.tenant_extraction_policy FOR UPDATE TO mda_authenticated
  USING (tenant_id = mda.current_tenant_id() AND mda.actor_role(tenant_id) = 'admin') WITH CHECK (tenant_id = mda.current_tenant_id() AND mda.actor_role(tenant_id) = 'admin');
CREATE POLICY tenant_extraction_policy_service_read ON mda.tenant_extraction_policy FOR SELECT TO mda_service USING (tenant_id = mda.current_tenant_id() AND mda.actor_is_service());
GRANT SELECT ON mda.tenant_extraction_policy TO mda_authenticated, mda_service;
GRANT INSERT (tenant_id, config_ids, max_calls_per_document, max_calls_per_job_day, max_calls_per_tenant_day, deadline_seconds) ON mda.tenant_extraction_policy TO mda_authenticated;
GRANT UPDATE (config_ids, max_calls_per_document, max_calls_per_job_day, max_calls_per_tenant_day, deadline_seconds, version) ON mda.tenant_extraction_policy TO mda_authenticated;

-- ---------------------------------------------------------------- results: one per released document version (the upload's released object)
CREATE TABLE mda.extraction_results (
  id                 uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  tenant_id          uuid NOT NULL REFERENCES mda.tenants(id),
  upload_id          uuid NOT NULL,
  object_id          uuid NOT NULL,
  state              text NOT NULL DEFAULT 'pending' CHECK (state IN ('pending','extracted','needs_review','failed_recoverable','reviewed')),
  reason             text CHECK (reason IS NULL OR reason ~ '^[a-z_:]{3,80}$'),
  doc_type           text CHECK (doc_type IS NULL OR doc_type ~ '^[a-z0-9_]{2,40}$'),
  vat_number_present boolean,
  config_id          uuid REFERENCES mda.model_configs(id),
  prompt_version     text CHECK (prompt_version IS NULL OR prompt_version ~ '^v[0-9]{1,3}$'),
  prompt_sha256      text CHECK (prompt_sha256 IS NULL OR prompt_sha256 ~ '^[0-9a-f]{64}$'),
  schema_version     integer CHECK (schema_version IS NULL OR schema_version BETWEEN 1 AND 1000),
  flags              text[] NOT NULL DEFAULT '{}' CHECK (cardinality(flags) <= 40),
  version            integer NOT NULL DEFAULT 1 CHECK (version >= 1),
  decided_at         timestamptz,
  created_at timestamptz NOT NULL, created_by uuid NOT NULL REFERENCES mda.users(id),
  updated_at timestamptz NOT NULL, updated_by uuid NOT NULL REFERENCES mda.users(id),
  UNIQUE (tenant_id, id),
  UNIQUE (tenant_id, upload_id),
  FOREIGN KEY (tenant_id, upload_id) REFERENCES mda.uploads (tenant_id, id),
  FOREIGN KEY (tenant_id, object_id) REFERENCES mda.storage_objects (tenant_id, id),
  CHECK (state <> 'pending' OR (doc_type IS NULL AND config_id IS NULL AND decided_at IS NULL)),
  CHECK (state <> 'failed_recoverable' OR (reason IS NOT NULL AND doc_type IS NULL)),
  CHECK (state NOT IN ('extracted','needs_review','reviewed') OR (doc_type IS NOT NULL AND config_id IS NOT NULL AND prompt_sha256 IS NOT NULL AND schema_version IS NOT NULL))
);
CREATE FUNCTION mda.extraction_result_transition() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  IF TG_OP = 'INSERT' THEN
    IF NEW.state <> 'pending' OR NEW.version <> 1 THEN RAISE EXCEPTION 'a result is created pending' USING ERRCODE = '42501'; END IF;
    RETURN NEW;
  END IF;
  IF NEW.version <> OLD.version + 1 THEN RAISE EXCEPTION 'result version must move by one' USING ERRCODE = '40001'; END IF;
  IF NOT ((OLD.state = 'pending' AND NEW.state IN ('extracted','needs_review','failed_recoverable'))
       OR (OLD.state = 'failed_recoverable' AND NEW.state = 'pending')
       OR (OLD.state IN ('extracted','needs_review','reviewed') AND NEW.state IN ('needs_review','reviewed') AND OLD.doc_type IS NOT DISTINCT FROM NEW.doc_type
           AND OLD.config_id IS NOT DISTINCT FROM NEW.config_id)) THEN
    RAISE EXCEPTION 'extraction result transition % -> % is not allowed', OLD.state, NEW.state USING ERRCODE = '42501';
  END IF;
  IF OLD.state = 'needs_review' AND NEW.state = 'needs_review' AND OLD.flags IS DISTINCT FROM NEW.flags THEN
    RAISE EXCEPTION 'review cannot rewrite the flags the worker recorded' USING ERRCODE = '42501';
  END IF;
  NEW.decided_at := CASE WHEN NEW.state = 'pending' THEN NULL WHEN OLD.state = 'pending' THEN now() ELSE OLD.decided_at END;
  IF NEW.state = 'pending' THEN NEW.reason := NULL; END IF;
  RETURN NEW;
END $$;
CREATE TRIGGER extraction_results_0_transition BEFORE INSERT OR UPDATE ON mda.extraction_results FOR EACH ROW EXECUTE FUNCTION mda.extraction_result_transition();
CREATE TRIGGER extraction_results_stamp BEFORE INSERT OR UPDATE ON mda.extraction_results FOR EACH ROW EXECUTE FUNCTION mda.stamp_actor('tenant_id','upload_id','object_id');
CREATE TRIGGER extraction_results_no_delete BEFORE DELETE OR TRUNCATE ON mda.extraction_results FOR EACH STATEMENT EXECUTE FUNCTION mda.forbid_change();
CREATE TRIGGER extraction_results_audit AFTER INSERT OR UPDATE ON mda.extraction_results FOR EACH ROW EXECUTE FUNCTION mda.audit_row();
ALTER TABLE mda.extraction_results ENABLE ROW LEVEL SECURITY; ALTER TABLE mda.extraction_results FORCE ROW LEVEL SECURITY;
CREATE POLICY extraction_results_staff_read ON mda.extraction_results FOR SELECT TO mda_authenticated USING (tenant_id = mda.current_tenant_id() AND mda.actor_role(tenant_id) IS NOT NULL);
CREATE POLICY extraction_results_service_read ON mda.extraction_results FOR SELECT TO mda_service USING (tenant_id = mda.current_tenant_id() AND mda.actor_is_service());
CREATE POLICY extraction_results_service_update ON mda.extraction_results FOR UPDATE TO mda_service
  USING (tenant_id = mda.current_tenant_id() AND mda.actor_is_service()) WITH CHECK (tenant_id = mda.current_tenant_id() AND mda.actor_is_service());
GRANT SELECT ON mda.extraction_results TO mda_authenticated, mda_service;
GRANT UPDATE (state, reason, doc_type, vat_number_present, config_id, prompt_version, prompt_sha256, schema_version, flags, version) ON mda.extraction_results TO mda_service;

-- ---------------------------------------------------------------- fields: the current value of each field, with its evidence and flags
CREATE TABLE mda.extraction_fields (
  id                uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  tenant_id         uuid NOT NULL REFERENCES mda.tenants(id),
  upload_id         uuid NOT NULL,
  name              text NOT NULL CHECK (name IN ('document_date','total','counterparty','addressed_to','period_start','period_end')),
  status            text NOT NULL CHECK (status IN ('verified','needs_review','absent','confirmed','corrected')),
  source            text NOT NULL DEFAULT 'model' CHECK (source IN ('model','reviewer')),
  original_text     text CHECK (original_text IS NULL OR (length(original_text) <= 200 AND original_text !~ '[\x00-\x08\x0b\x0c\x0e-\x1f]')),
  page              integer CHECK (page IS NULL OR page BETWEEN 1 AND 20),
  quote             text CHECK (quote IS NULL OR (length(quote) <= 400 AND quote !~ '[\x00-\x08\x0b\x0c\x0e-\x1f]')),
  value_date        date,
  value_amount      numeric(18,4),
  currency          text CHECK (currency IS NULL OR currency ~ '^[A-Z]{3}$'),
  value_text        text CHECK (value_text IS NULL OR (length(value_text) <= 200 AND value_text !~ '[[:cntrl:]]')),
  evidence_verified boolean NOT NULL DEFAULT false,
  flags             text[] NOT NULL DEFAULT '{}' CHECK (cardinality(flags) <= 20),
  alternatives      text[] NOT NULL DEFAULT '{}' CHECK (cardinality(alternatives) <= 5),
  created_at timestamptz NOT NULL, created_by uuid NOT NULL REFERENCES mda.users(id),
  updated_at timestamptz NOT NULL, updated_by uuid NOT NULL REFERENCES mda.users(id),
  UNIQUE (tenant_id, id),
  UNIQUE (tenant_id, upload_id, name),
  FOREIGN KEY (tenant_id, upload_id) REFERENCES mda.extraction_results (tenant_id, upload_id),
  CHECK (status <> 'verified' OR (evidence_verified AND cardinality(flags) = 0 AND source = 'model')),
  CHECK (status <> 'absent' OR (value_date IS NULL AND value_amount IS NULL AND value_text IS NULL)),
  CHECK (name NOT IN ('document_date','period_start','period_end') OR (value_amount IS NULL AND value_text IS NULL)),
  CHECK (name <> 'total' OR (value_date IS NULL AND value_text IS NULL)),
  CHECK (source <> 'reviewer' OR name <> 'total' OR (value_amount IS NULL) = (currency IS NULL)),
  CHECK (name NOT IN ('counterparty','addressed_to') OR (value_date IS NULL AND value_amount IS NULL))
);
-- Fields are written by the worker only while the result is still pending (in the decision transaction); after that only review changes them.
CREATE FUNCTION mda.extraction_field_guard() RETURNS trigger LANGUAGE plpgsql AS $$           -- invoker: current_user is the writing role
DECLARE st text;
BEGIN
  SELECT r.state INTO st FROM mda.extraction_results r WHERE r.tenant_id = NEW.tenant_id AND r.upload_id = NEW.upload_id;
  IF TG_OP = 'INSERT' THEN
    IF st IS DISTINCT FROM 'pending' OR NEW.source <> 'model' OR NEW.status IN ('confirmed','corrected') THEN
      RAISE EXCEPTION 'fields are recorded by the worker, for a pending result' USING ERRCODE = '42501';
    END IF;
    RETURN NEW;
  END IF;
  IF current_user <> 'mda_review' THEN RAISE EXCEPTION 'a recorded field changes only through review' USING ERRCODE = '42501'; END IF;
  IF NEW.status NOT IN ('confirmed','corrected') OR NEW.source <> 'reviewer' THEN RAISE EXCEPTION 'review sets confirmed or corrected' USING ERRCODE = '42501'; END IF;
  IF NEW.original_text IS DISTINCT FROM OLD.original_text OR NEW.quote IS DISTINCT FROM OLD.quote OR NEW.page IS DISTINCT FROM OLD.page
     OR NEW.evidence_verified IS DISTINCT FROM OLD.evidence_verified OR NEW.flags IS DISTINCT FROM OLD.flags THEN
    RAISE EXCEPTION 'the reported text, its evidence and its flags are kept as recorded' USING ERRCODE = '42501';
  END IF;
  RETURN NEW;
END $$;
CREATE TRIGGER extraction_fields_0_guard BEFORE INSERT OR UPDATE ON mda.extraction_fields FOR EACH ROW EXECUTE FUNCTION mda.extraction_field_guard();
CREATE TRIGGER extraction_fields_stamp BEFORE INSERT OR UPDATE ON mda.extraction_fields FOR EACH ROW EXECUTE FUNCTION mda.stamp_actor('tenant_id','upload_id','name');
CREATE TRIGGER extraction_fields_no_delete BEFORE DELETE OR TRUNCATE ON mda.extraction_fields FOR EACH STATEMENT EXECUTE FUNCTION mda.forbid_change();
CREATE TRIGGER extraction_fields_audit AFTER INSERT OR UPDATE ON mda.extraction_fields FOR EACH ROW EXECUTE FUNCTION mda.audit_row();
ALTER TABLE mda.extraction_fields ENABLE ROW LEVEL SECURITY; ALTER TABLE mda.extraction_fields FORCE ROW LEVEL SECURITY;
CREATE POLICY extraction_fields_staff_read ON mda.extraction_fields FOR SELECT TO mda_authenticated USING (tenant_id = mda.current_tenant_id() AND mda.actor_role(tenant_id) IS NOT NULL);
CREATE POLICY extraction_fields_service_read ON mda.extraction_fields FOR SELECT TO mda_service USING (tenant_id = mda.current_tenant_id() AND mda.actor_is_service());
CREATE POLICY extraction_fields_service_insert ON mda.extraction_fields FOR INSERT TO mda_service WITH CHECK (tenant_id = mda.current_tenant_id() AND mda.actor_is_service());
GRANT SELECT ON mda.extraction_fields TO mda_authenticated, mda_service;
GRANT INSERT (tenant_id, upload_id, name, status, original_text, page, quote, value_date, value_amount, currency, value_text, evidence_verified, flags, alternatives)
  ON mda.extraction_fields TO mda_service;

-- ---------------------------------------------------------------- reviews: every correction or confirmation, with its reason (immutable history)
CREATE TABLE mda.field_reviews (
  id             uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  tenant_id      uuid NOT NULL REFERENCES mda.tenants(id),
  upload_id      uuid NOT NULL,
  field          text NOT NULL CHECK (field IN ('document_date','total','counterparty','addressed_to','period_start','period_end')),
  action         text NOT NULL CHECK (action IN ('confirm','correct','clear')),
  old_value      jsonb NOT NULL,
  new_value      jsonb NOT NULL,
  reason         text NOT NULL CHECK (length(btrim(reason)) BETWEEN 3 AND 500 AND reason !~ '[\x00-\x08\x0b\x0c\x0e-\x1f]'),
  result_version integer NOT NULL CHECK (result_version >= 1),
  created_at timestamptz NOT NULL, created_by uuid NOT NULL REFERENCES mda.users(id),
  updated_at timestamptz NOT NULL, updated_by uuid NOT NULL REFERENCES mda.users(id),
  UNIQUE (tenant_id, id),
  FOREIGN KEY (tenant_id, upload_id) REFERENCES mda.extraction_results (tenant_id, upload_id)
);
CREATE INDEX field_reviews_upload_idx ON mda.field_reviews (tenant_id, upload_id, created_at);
CREATE TRIGGER field_reviews_stamp BEFORE INSERT OR UPDATE ON mda.field_reviews FOR EACH ROW EXECUTE FUNCTION mda.stamp_actor('tenant_id','upload_id');
CREATE TRIGGER field_reviews_immutable BEFORE UPDATE OR DELETE OR TRUNCATE ON mda.field_reviews FOR EACH STATEMENT EXECUTE FUNCTION mda.forbid_change();
CREATE TRIGGER field_reviews_audit AFTER INSERT ON mda.field_reviews FOR EACH ROW EXECUTE FUNCTION mda.audit_row();
ALTER TABLE mda.field_reviews ENABLE ROW LEVEL SECURITY; ALTER TABLE mda.field_reviews FORCE ROW LEVEL SECURITY;
CREATE POLICY field_reviews_staff_read ON mda.field_reviews FOR SELECT TO mda_authenticated USING (tenant_id = mda.current_tenant_id() AND mda.actor_role(tenant_id) IS NOT NULL);
GRANT SELECT ON mda.field_reviews TO mda_authenticated;

-- ---------------------------------------------------------------- attempts: one row per provider call (or skip/refusal), immutable; raw replies apart, admin-only
CREATE TABLE mda.extraction_attempts (
  id            uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  tenant_id     uuid NOT NULL REFERENCES mda.tenants(id),
  upload_id     uuid NOT NULL,
  run           integer NOT NULL CHECK (run BETWEEN 1 AND 100),
  seq           integer NOT NULL CHECK (seq BETWEEN 1 AND 50),
  config_id     uuid REFERENCES mda.model_configs(id),
  outcome       text NOT NULL CHECK (outcome IN ('ok','rate_limited','quota_exhausted','auth','model_not_found','bad_request','server_error','timeout','network',
                                               'malformed_response','model_mismatch','malformed_json','not_an_object','schema_invalid','refused_budget',
                                               'skipped_unsupported_input','skipped_blocked')),
  http_status   integer CHECK (http_status IS NULL OR http_status BETWEEN 100 AND 599),
  retry_after   numeric(10,2) CHECK (retry_after IS NULL OR retry_after >= 0),
  model_seen    text CHECK (model_seen IS NULL OR (length(model_seen) <= 80 AND model_seen !~ '[[:cntrl:]]')),
  input_tokens  integer CHECK (input_tokens IS NULL OR input_tokens >= 0),
  output_tokens integer CHECK (output_tokens IS NULL OR output_tokens >= 0),
  latency_ms    integer NOT NULL DEFAULT 0 CHECK (latency_ms >= 0),
  detail        text CHECK (detail IS NULL OR (length(detail) <= 300 AND detail !~ '[[:cntrl:]]')),
  created_at timestamptz NOT NULL, created_by uuid NOT NULL REFERENCES mda.users(id),
  updated_at timestamptz NOT NULL, updated_by uuid NOT NULL REFERENCES mda.users(id),
  UNIQUE (tenant_id, id),
  UNIQUE (tenant_id, upload_id, run, seq),
  FOREIGN KEY (tenant_id, upload_id) REFERENCES mda.extraction_results (tenant_id, upload_id)
);
CREATE TRIGGER extraction_attempts_stamp BEFORE INSERT OR UPDATE ON mda.extraction_attempts FOR EACH ROW EXECUTE FUNCTION mda.stamp_actor();
CREATE TRIGGER extraction_attempts_immutable BEFORE UPDATE OR DELETE OR TRUNCATE ON mda.extraction_attempts FOR EACH STATEMENT EXECUTE FUNCTION mda.forbid_change();
ALTER TABLE mda.extraction_attempts ENABLE ROW LEVEL SECURITY; ALTER TABLE mda.extraction_attempts FORCE ROW LEVEL SECURITY;
CREATE POLICY extraction_attempts_staff_read ON mda.extraction_attempts FOR SELECT TO mda_authenticated USING (tenant_id = mda.current_tenant_id() AND mda.actor_role(tenant_id) IS NOT NULL);
CREATE POLICY extraction_attempts_service_read ON mda.extraction_attempts FOR SELECT TO mda_service USING (tenant_id = mda.current_tenant_id() AND mda.actor_is_service());
CREATE POLICY extraction_attempts_service_insert ON mda.extraction_attempts FOR INSERT TO mda_service WITH CHECK (tenant_id = mda.current_tenant_id() AND mda.actor_is_service());
GRANT SELECT ON mda.extraction_attempts TO mda_authenticated, mda_service;
GRANT INSERT (tenant_id, upload_id, run, seq, config_id, outcome, http_status, retry_after, model_seen, input_tokens, output_tokens, latency_ms, detail)
  ON mda.extraction_attempts TO mda_service;

CREATE TABLE mda.extraction_raw_replies (
  id          uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  tenant_id   uuid NOT NULL REFERENCES mda.tenants(id),
  attempt_id  uuid NOT NULL,
  raw_reply   text NOT NULL CHECK (octet_length(raw_reply) <= 65536),
  created_at timestamptz NOT NULL, created_by uuid NOT NULL REFERENCES mda.users(id),
  updated_at timestamptz NOT NULL, updated_by uuid NOT NULL REFERENCES mda.users(id),
  UNIQUE (tenant_id, id),
  UNIQUE (tenant_id, attempt_id),
  FOREIGN KEY (tenant_id, attempt_id) REFERENCES mda.extraction_attempts (tenant_id, id)
);
CREATE TRIGGER extraction_raw_replies_stamp BEFORE INSERT OR UPDATE ON mda.extraction_raw_replies FOR EACH ROW EXECUTE FUNCTION mda.stamp_actor();
CREATE TRIGGER extraction_raw_replies_immutable BEFORE UPDATE OR DELETE OR TRUNCATE ON mda.extraction_raw_replies FOR EACH STATEMENT EXECUTE FUNCTION mda.forbid_change();
ALTER TABLE mda.extraction_raw_replies ENABLE ROW LEVEL SECURITY; ALTER TABLE mda.extraction_raw_replies FORCE ROW LEVEL SECURITY;
CREATE POLICY extraction_raw_replies_admin_read ON mda.extraction_raw_replies FOR SELECT TO mda_authenticated USING (tenant_id = mda.current_tenant_id() AND mda.actor_role(tenant_id) = 'admin');
CREATE POLICY extraction_raw_replies_service_insert ON mda.extraction_raw_replies FOR INSERT TO mda_service WITH CHECK (tenant_id = mda.current_tenant_id() AND mda.actor_is_service());
GRANT SELECT ON mda.extraction_raw_replies TO mda_authenticated;
GRANT INSERT (tenant_id, attempt_id, raw_reply) ON mda.extraction_raw_replies TO mda_service;

-- ---------------------------------------------------------------- usage: calls per tenant per UTC day and per job per UTC day (written only by reserve_extraction_call)
CREATE TABLE mda.extraction_usage (
  id         uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  tenant_id  uuid NOT NULL REFERENCES mda.tenants(id),
  day        date NOT NULL,
  scope      text NOT NULL CHECK (scope IN ('tenant','job')),
  scope_id   uuid NOT NULL,
  calls      integer NOT NULL DEFAULT 0 CHECK (calls BETWEEN 0 AND 300),
  created_at timestamptz NOT NULL, created_by uuid NOT NULL REFERENCES mda.users(id),
  updated_at timestamptz NOT NULL, updated_by uuid NOT NULL REFERENCES mda.users(id),
  UNIQUE (tenant_id, id),
  UNIQUE (tenant_id, day, scope, scope_id),
  CHECK (scope <> 'tenant' OR scope_id = tenant_id)
);
CREATE FUNCTION mda.extraction_usage_guard() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  IF NEW.calls < OLD.calls THEN RAISE EXCEPTION 'usage counters never go back' USING ERRCODE = '42501'; END IF;
  RETURN NEW;
END $$;
CREATE TRIGGER extraction_usage_0_guard BEFORE UPDATE ON mda.extraction_usage FOR EACH ROW EXECUTE FUNCTION mda.extraction_usage_guard();
CREATE TRIGGER extraction_usage_stamp BEFORE INSERT OR UPDATE ON mda.extraction_usage FOR EACH ROW EXECUTE FUNCTION mda.stamp_actor('tenant_id','day','scope','scope_id');
CREATE TRIGGER extraction_usage_no_delete BEFORE DELETE OR TRUNCATE ON mda.extraction_usage FOR EACH STATEMENT EXECUTE FUNCTION mda.forbid_change();
ALTER TABLE mda.extraction_usage ENABLE ROW LEVEL SECURITY; ALTER TABLE mda.extraction_usage FORCE ROW LEVEL SECURITY;
CREATE POLICY extraction_usage_staff_read ON mda.extraction_usage FOR SELECT TO mda_authenticated USING (tenant_id = mda.current_tenant_id() AND mda.actor_role(tenant_id) IS NOT NULL);
CREATE POLICY extraction_usage_service_read ON mda.extraction_usage FOR SELECT TO mda_service USING (tenant_id = mda.current_tenant_id() AND mda.actor_is_service());
GRANT SELECT ON mda.extraction_usage TO mda_authenticated, mda_service;

-- ---------------------------------------------------------------- extraction_jobs: the durable queue (same machinery as intake_jobs)
CREATE TABLE mda.extraction_jobs (
  id           uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  tenant_id    uuid NOT NULL REFERENCES mda.tenants(id),
  upload_id    uuid NOT NULL,
  state        text NOT NULL DEFAULT 'queued' CHECK (state IN ('queued','running','done','dead')),
  attempts     integer NOT NULL DEFAULT 0 CHECK (attempts >= 0),
  max_attempts integer NOT NULL DEFAULT 4 CHECK (max_attempts BETWEEN 1 AND 50),
  run          integer NOT NULL DEFAULT 1 CHECK (run BETWEEN 1 AND 100),
  run_after    timestamptz NOT NULL DEFAULT now(),
  lease_owner  text CHECK (lease_owner IS NULL OR lease_owner ~ '^[A-Za-z0-9._:-]{1,100}$'),
  lease_until  timestamptz,
  last_error   text CHECK (last_error IS NULL OR last_error ~ '^[a-z_:]{3,80}$'),
  created_at timestamptz NOT NULL, created_by uuid NOT NULL REFERENCES mda.users(id),
  updated_at timestamptz NOT NULL, updated_by uuid NOT NULL REFERENCES mda.users(id),
  UNIQUE (tenant_id, id),
  UNIQUE (tenant_id, upload_id),
  FOREIGN KEY (tenant_id, upload_id) REFERENCES mda.extraction_results (tenant_id, upload_id),
  CHECK ((state = 'running') = (lease_owner IS NOT NULL AND lease_until IS NOT NULL))
);
CREATE INDEX extraction_jobs_due_idx ON mda.extraction_jobs (run_after) WHERE state IN ('queued','running');
CREATE TRIGGER extraction_jobs_stamp BEFORE INSERT OR UPDATE ON mda.extraction_jobs FOR EACH ROW EXECUTE FUNCTION mda.stamp_actor('tenant_id','upload_id');
CREATE TRIGGER extraction_jobs_no_delete BEFORE DELETE OR TRUNCATE ON mda.extraction_jobs FOR EACH STATEMENT EXECUTE FUNCTION mda.forbid_change();
ALTER TABLE mda.extraction_jobs ENABLE ROW LEVEL SECURITY; ALTER TABLE mda.extraction_jobs FORCE ROW LEVEL SECURITY;
CREATE POLICY extraction_jobs_service_read ON mda.extraction_jobs FOR SELECT TO mda_service USING (tenant_id = mda.current_tenant_id() AND mda.actor_is_service());
CREATE POLICY extraction_jobs_service_update ON mda.extraction_jobs FOR UPDATE TO mda_service
  USING (tenant_id = mda.current_tenant_id() AND mda.actor_is_service()) WITH CHECK (tenant_id = mda.current_tenant_id() AND mda.actor_is_service());
GRANT SELECT ON mda.extraction_jobs TO mda_service;
GRANT UPDATE (state, run_after, lease_owner, lease_until, last_error) ON mda.extraction_jobs TO mda_service;

-- the queue definer role (mda_queue, from 0005) also runs the extraction queue, the budget and the retry request
GRANT SELECT, INSERT, UPDATE ON mda.extraction_jobs TO mda_queue;
CREATE POLICY extraction_jobs_queue_read   ON mda.extraction_jobs FOR SELECT TO mda_queue USING (true);
CREATE POLICY extraction_jobs_queue_insert ON mda.extraction_jobs FOR INSERT TO mda_queue WITH CHECK (true);
CREATE POLICY extraction_jobs_queue_update ON mda.extraction_jobs FOR UPDATE TO mda_queue USING (true) WITH CHECK (true);
GRANT SELECT (tenant_id, upload_id, state, version, reason), INSERT (tenant_id, upload_id, object_id), UPDATE (state, reason, version) ON mda.extraction_results TO mda_queue;
CREATE POLICY extraction_results_queue_read   ON mda.extraction_results FOR SELECT TO mda_queue USING (true);
CREATE POLICY extraction_results_queue_insert ON mda.extraction_results FOR INSERT TO mda_queue WITH CHECK (true);
CREATE POLICY extraction_results_queue_update ON mda.extraction_results FOR UPDATE TO mda_queue USING (true) WITH CHECK (true);
GRANT SELECT, INSERT, UPDATE (calls) ON mda.extraction_usage TO mda_queue;
CREATE POLICY extraction_usage_queue_read   ON mda.extraction_usage FOR SELECT TO mda_queue USING (tenant_id = mda.current_tenant_id());
CREATE POLICY extraction_usage_queue_insert ON mda.extraction_usage FOR INSERT TO mda_queue WITH CHECK (tenant_id = mda.current_tenant_id());
CREATE POLICY extraction_usage_queue_update ON mda.extraction_usage FOR UPDATE TO mda_queue USING (tenant_id = mda.current_tenant_id()) WITH CHECK (tenant_id = mda.current_tenant_id());
GRANT SELECT (tenant_id, max_calls_per_job_day, max_calls_per_tenant_day) ON mda.tenant_extraction_policy TO mda_queue;
CREATE POLICY tenant_extraction_policy_queue_read ON mda.tenant_extraction_policy FOR SELECT TO mda_queue USING (tenant_id = mda.current_tenant_id());
GRANT SELECT (id, tenant_id, job_id, released_object_id) ON mda.uploads TO mda_queue;
CREATE POLICY uploads_queue_read ON mda.uploads FOR SELECT TO mda_queue USING (tenant_id = mda.current_tenant_id());

-- Enqueue: when an upload turns clean, its pending result and its extraction job are created in the same transaction.
CREATE FUNCTION mda.enqueue_extraction() RETURNS trigger LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, mda AS $$
BEGIN
  INSERT INTO mda.extraction_results (tenant_id, upload_id, object_id) VALUES (NEW.tenant_id, NEW.id, NEW.released_object_id) ON CONFLICT (tenant_id, upload_id) DO NOTHING;
  INSERT INTO mda.extraction_jobs (tenant_id, upload_id) VALUES (NEW.tenant_id, NEW.id) ON CONFLICT (tenant_id, upload_id) DO NOTHING;
  RETURN NULL;
END $$;

CREATE FUNCTION mda.claim_extraction_job(p_worker text, p_lease_seconds integer)
RETURNS TABLE (job_id uuid, tenant_id uuid, upload_id uuid, attempts integer, max_attempts integer, run integer)
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, mda AS $$
#variable_conflict use_column
DECLARE j mda.extraction_jobs;
BEGIN
  IF NOT mda.actor_is_service() THEN RAISE EXCEPTION 'only the internal service may claim extraction jobs' USING ERRCODE = '42501'; END IF;
  IF p_lease_seconds IS NULL OR p_lease_seconds NOT BETWEEN 1 AND 3600 THEN RAISE EXCEPTION 'lease must be 1..3600 seconds' USING ERRCODE = '22023'; END IF;
  SELECT * INTO j FROM mda.extraction_jobs q
   WHERE (q.state = 'queued' AND q.run_after <= clock_timestamp()) OR (q.state = 'running' AND q.lease_until < clock_timestamp())
   ORDER BY q.run_after, q.id LIMIT 1 FOR UPDATE SKIP LOCKED;
  IF NOT FOUND THEN RETURN; END IF;
  UPDATE mda.extraction_jobs q SET state = 'running', lease_owner = p_worker, lease_until = clock_timestamp() + make_interval(secs => p_lease_seconds),
         attempts = q.attempts + 1 WHERE q.id = j.id;
  RETURN QUERY SELECT j.id, j.tenant_id, j.upload_id, j.attempts + 1, j.max_attempts, j.run;
END $$;

-- Reserve ONE provider call against the tenant's daily cap and the job's daily cap, atomically (row locks): concurrent workers can never exceed a cap.
CREATE FUNCTION mda.reserve_extraction_call(p_upload uuid) RETURNS boolean
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, mda AS $$
DECLARE tid uuid := mda.current_tenant_id(); job uuid; cap_t integer; cap_j integer; d date := (now() AT TIME ZONE 'UTC')::date; nt integer; nj integer;
BEGIN
  IF NOT mda.actor_is_service() OR tid IS NULL THEN RAISE EXCEPTION 'only the internal service may reserve extraction calls' USING ERRCODE = '42501'; END IF;
  SELECT u.job_id INTO job FROM mda.uploads u WHERE u.tenant_id = tid AND u.id = p_upload;
  SELECT p.max_calls_per_tenant_day, p.max_calls_per_job_day INTO cap_t, cap_j FROM mda.tenant_extraction_policy p WHERE p.tenant_id = tid;
  IF job IS NULL OR cap_t IS NULL THEN RETURN false; END IF;
  INSERT INTO mda.extraction_usage (tenant_id, day, scope, scope_id) VALUES (tid, d, 'tenant', tid), (tid, d, 'job', job) ON CONFLICT (tenant_id, day, scope, scope_id) DO NOTHING;
  SELECT calls INTO nt FROM mda.extraction_usage WHERE tenant_id = tid AND day = d AND scope = 'tenant' AND scope_id = tid FOR UPDATE;
  SELECT calls INTO nj FROM mda.extraction_usage WHERE tenant_id = tid AND day = d AND scope = 'job' AND scope_id = job FOR UPDATE;
  IF nt >= cap_t OR nj >= cap_j THEN RETURN false; END IF;
  UPDATE mda.extraction_usage SET calls = calls + 1 WHERE tenant_id = tid AND day = d AND ((scope = 'tenant' AND scope_id = tid) OR (scope = 'job' AND scope_id = job));
  RETURN true;
END $$;

-- Staff ask for a failed extraction to be tried again (reviewer or admin). Only a failed_recoverable result can be retried: a decided one keeps its reviews.
CREATE FUNCTION mda.request_extraction_retry(p_upload uuid) RETURNS integer
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, mda AS $$
DECLARE tid uuid := mda.current_tenant_id(); r record;
BEGIN
  IF tid IS NULL OR mda.actor_role(tid) NOT IN ('admin','reviewer') OR mda.actor_role(tid) IS NULL THEN
    RAISE EXCEPTION 'only a reviewer or an admin can retry an extraction' USING ERRCODE = '42501';
  END IF;
  SELECT x.state, x.version INTO r FROM mda.extraction_results x WHERE x.tenant_id = tid AND x.upload_id = p_upload FOR UPDATE;
  IF NOT FOUND THEN RAISE EXCEPTION 'no extraction for this document' USING ERRCODE = 'P0002'; END IF;
  IF r.state <> 'failed_recoverable' THEN RAISE EXCEPTION 'only a failed extraction can be retried (state %)', r.state USING ERRCODE = '55000'; END IF;
  UPDATE mda.extraction_results SET state = 'pending', version = r.version + 1 WHERE tenant_id = tid AND upload_id = p_upload;
  UPDATE mda.extraction_jobs SET state = 'queued', attempts = 0, run = run + 1, run_after = clock_timestamp(), lease_owner = NULL, lease_until = NULL, last_error = NULL
   WHERE tenant_id = tid AND upload_id = p_upload;
  RETURN r.version + 1;
END $$;

CREATE FUNCTION mda.extraction_queue_health()
RETURNS TABLE (state text, jobs bigint, oldest_run_after timestamptz, expired_leases bigint)
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog, mda AS $$
  SELECT q.state, count(*), min(q.run_after), count(*) FILTER (WHERE q.state = 'running' AND q.lease_until < clock_timestamp())
  FROM mda.extraction_jobs q WHERE mda.actor_is_service() GROUP BY q.state ORDER BY q.state
$$;

GRANT EXECUTE ON FUNCTION mda.claim_extraction_job(text, integer), mda.reserve_extraction_call(uuid), mda.extraction_queue_health() TO mda_service;
GRANT EXECUTE ON FUNCTION mda.request_extraction_retry(uuid) TO mda_authenticated;
GRANT EXECUTE ON FUNCTION mda.enqueue_extraction() TO mda_authenticated, mda_service;
SET LOCAL ROLE mda_policy;
GRANT EXECUTE ON FUNCTION mda.actor_role(uuid) TO mda_queue;
SET LOCAL ROLE mda_owner;
GRANT CREATE ON SCHEMA mda TO mda_queue;
ALTER FUNCTION mda.enqueue_extraction() OWNER TO mda_queue;
ALTER FUNCTION mda.claim_extraction_job(text, integer) OWNER TO mda_queue;
ALTER FUNCTION mda.reserve_extraction_call(uuid) OWNER TO mda_queue;
ALTER FUNCTION mda.request_extraction_retry(uuid) OWNER TO mda_queue;
ALTER FUNCTION mda.extraction_queue_health() OWNER TO mda_queue;
REVOKE CREATE ON SCHEMA mda FROM mda_queue;
SET LOCAL ROLE mda_queue;
GRANT EXECUTE ON FUNCTION mda.enqueue_extraction() TO mda_owner;
SET LOCAL ROLE mda_owner;
CREATE TRIGGER uploads_4_enqueue_extraction AFTER UPDATE OF state ON mda.uploads FOR EACH ROW
  WHEN (NEW.state = 'clean' AND OLD.state IS DISTINCT FROM 'clean') EXECUTE FUNCTION mda.enqueue_extraction();

-- ---------------------------------------------------------------- review: one definer function, owned by mda_review, checks the version the reviewer saw
-- p_changes: [{"field": "total", "action": "correct", "amount": "12.50", "currency": "GBP"}, {"field": "document_date", "action": "confirm"},
--             {"field": "counterparty", "action": "correct", "text": "Acme Ltd"}, {"field": "period_end", "action": "clear"}]
-- A stale version is refused (40001, the API answers 409). Every change is kept in field_reviews with the old and new value and the reason.
GRANT SELECT, UPDATE (status, source, value_date, value_amount, currency, value_text) ON mda.extraction_fields TO mda_review;
CREATE POLICY extraction_fields_review_read ON mda.extraction_fields FOR SELECT TO mda_review USING (tenant_id = mda.current_tenant_id());
CREATE POLICY extraction_fields_review_update ON mda.extraction_fields FOR UPDATE TO mda_review USING (tenant_id = mda.current_tenant_id()) WITH CHECK (tenant_id = mda.current_tenant_id());
GRANT SELECT (tenant_id, upload_id, state, version, doc_type, config_id, flags), UPDATE (state, version) ON mda.extraction_results TO mda_review;
CREATE POLICY extraction_results_review_read ON mda.extraction_results FOR SELECT TO mda_review USING (tenant_id = mda.current_tenant_id());
CREATE POLICY extraction_results_review_update ON mda.extraction_results FOR UPDATE TO mda_review USING (tenant_id = mda.current_tenant_id()) WITH CHECK (tenant_id = mda.current_tenant_id());
GRANT INSERT (tenant_id, upload_id, field, action, old_value, new_value, reason, result_version) ON mda.field_reviews TO mda_review;
CREATE POLICY field_reviews_review_insert ON mda.field_reviews FOR INSERT TO mda_review WITH CHECK (tenant_id = mda.current_tenant_id());

CREATE FUNCTION mda.review_extraction(p_upload uuid, p_version integer, p_changes jsonb, p_reason text) RETURNS integer
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, mda AS $$
DECLARE tid uuid := mda.current_tenant_id(); r record; c jsonb; f mda.extraction_fields; fld text; act text; nd date; na numeric; nc text; nt text;
        oldv jsonb; newv jsonb; open_left integer; seen text[] := '{}';
BEGIN
  IF tid IS NULL OR mda.actor_role(tid) IS NULL OR mda.actor_role(tid) NOT IN ('admin','reviewer') THEN
    RAISE EXCEPTION 'only a reviewer or an admin can review an extraction' USING ERRCODE = '42501';
  END IF;
  IF p_reason IS NULL OR length(btrim(p_reason)) NOT BETWEEN 3 AND 500 THEN RAISE EXCEPTION 'a reason of 3 to 500 characters is required' USING ERRCODE = '22023'; END IF;
  IF jsonb_typeof(p_changes) <> 'array' OR jsonb_array_length(p_changes) NOT BETWEEN 1 AND 6 THEN RAISE EXCEPTION 'between 1 and 6 changes' USING ERRCODE = '22023'; END IF;
  SELECT x.state, x.version INTO r FROM mda.extraction_results x WHERE x.tenant_id = tid AND x.upload_id = p_upload FOR UPDATE;
  IF NOT FOUND THEN RAISE EXCEPTION 'no extraction for this document' USING ERRCODE = 'P0002'; END IF;
  IF r.state NOT IN ('extracted','needs_review','reviewed') THEN RAISE EXCEPTION 'this extraction cannot be reviewed yet (state %)', r.state USING ERRCODE = '55000'; END IF;
  IF r.version <> p_version THEN RAISE EXCEPTION 'the extraction changed since you loaded it (version % now, % sent)', r.version, p_version USING ERRCODE = '40001'; END IF;
  FOR c IN SELECT * FROM jsonb_array_elements(p_changes) LOOP
    fld := c ->> 'field'; act := c ->> 'action';
    IF fld IS NULL OR fld = ANY (seen) THEN RAISE EXCEPTION 'each field once per review' USING ERRCODE = '22023'; END IF;
    seen := seen || fld;
    SELECT * INTO f FROM mda.extraction_fields x WHERE x.tenant_id = tid AND x.upload_id = p_upload AND x.name = fld FOR UPDATE;
    IF NOT FOUND THEN RAISE EXCEPTION 'unknown field %', fld USING ERRCODE = '22023'; END IF;
    IF (SELECT count(*) FROM jsonb_object_keys(c)) > 4 THEN RAISE EXCEPTION 'unexpected keys in a change' USING ERRCODE = '22023'; END IF;
    oldv := jsonb_build_object('status', f.status, 'date', f.value_date, 'amount', f.value_amount, 'currency', f.currency, 'text', f.value_text);
    nd := f.value_date; na := f.value_amount; nc := f.currency; nt := f.value_text;
    IF act = 'confirm' THEN
      IF f.status = 'absent' THEN RAISE EXCEPTION 'nothing to confirm in %', fld USING ERRCODE = '22023'; END IF;
      IF (fld IN ('document_date','period_start','period_end') AND nd IS NULL) OR (fld = 'total' AND (na IS NULL OR nc IS NULL)) OR (fld IN ('counterparty','addressed_to') AND nt IS NULL) THEN
        RAISE EXCEPTION '% has no complete value to confirm: correct it instead', fld USING ERRCODE = '22023';
      END IF;
    ELSIF act = 'correct' THEN
      IF fld IN ('document_date','period_start','period_end') THEN
        IF c ->> 'date' IS NULL OR (c ->> 'date') !~ '^\d{4}-\d{2}-\d{2}$' THEN RAISE EXCEPTION '% needs "date": YYYY-MM-DD', fld USING ERRCODE = '22023'; END IF;
        nd := (c ->> 'date')::date;
      ELSIF fld = 'total' THEN
        IF c ->> 'amount' IS NULL OR (c ->> 'amount') !~ '^-?\d{1,13}(\.\d{1,4})?$' OR c ->> 'currency' IS NULL OR (c ->> 'currency') !~ '^[A-Z]{3}$' THEN
          RAISE EXCEPTION 'total needs "amount" (a decimal as text) and "currency" (three capital letters)' USING ERRCODE = '22023';
        END IF;
        na := (c ->> 'amount')::numeric; nc := c ->> 'currency';
      ELSE
        IF c ->> 'text' IS NULL OR length(btrim(c ->> 'text')) NOT BETWEEN 1 AND 200 OR (c ->> 'text') ~ '[[:cntrl:]]' THEN RAISE EXCEPTION '% needs "text" of 1 to 200 characters', fld USING ERRCODE = '22023'; END IF;
        nt := btrim(c ->> 'text');
      END IF;
    ELSIF act = 'clear' THEN
      nd := NULL; na := NULL; nc := NULL; nt := NULL;
    ELSE RAISE EXCEPTION 'action must be confirm, correct or clear' USING ERRCODE = '22023';
    END IF;
    newv := jsonb_build_object('status', CASE WHEN act = 'confirm' THEN 'confirmed' ELSE 'corrected' END, 'date', nd, 'amount', na, 'currency', nc, 'text', nt);
    UPDATE mda.extraction_fields SET status = CASE WHEN act = 'confirm' THEN 'confirmed' ELSE 'corrected' END, source = 'reviewer',
           value_date = nd, value_amount = na, currency = nc, value_text = nt WHERE id = f.id;
    INSERT INTO mda.field_reviews (tenant_id, upload_id, field, action, old_value, new_value, reason, result_version)
    VALUES (tid, p_upload, fld, act, oldv, newv, btrim(p_reason), p_version);
  END LOOP;
  SELECT count(*) INTO open_left FROM mda.extraction_fields x WHERE x.tenant_id = tid AND x.upload_id = p_upload AND x.status = 'needs_review';
  UPDATE mda.extraction_results SET state = CASE WHEN open_left = 0 THEN 'reviewed' ELSE 'needs_review' END, version = p_version + 1
   WHERE tenant_id = tid AND upload_id = p_upload;
  RETURN p_version + 1;
END $$;
GRANT EXECUTE ON FUNCTION mda.review_extraction(uuid, integer, jsonb, text) TO mda_authenticated;
GRANT EXECUTE ON FUNCTION mda.current_actor_id(), mda.current_tenant_id() TO mda_review;
SET LOCAL ROLE mda_policy;
GRANT EXECUTE ON FUNCTION mda.actor_role(uuid) TO mda_review;
SET LOCAL ROLE mda_owner;
GRANT CREATE ON SCHEMA mda TO mda_review;
ALTER FUNCTION mda.review_extraction(uuid, integer, jsonb, text) OWNER TO mda_review;
REVOKE CREATE ON SCHEMA mda FROM mda_review;

-- the policy guard reads tenants and model_configs as its owner: hand it to the narrowest role that can do that reading
GRANT SELECT (id, is_synthetic) ON mda.tenants TO mda_queue;
CREATE POLICY tenants_queue_read ON mda.tenants FOR SELECT TO mda_queue USING (true);
GRANT SELECT (id, status, purpose) ON mda.model_configs TO mda_queue;
CREATE POLICY model_configs_queue_read ON mda.model_configs FOR SELECT TO mda_queue USING (true);
GRANT EXECUTE ON FUNCTION mda.extraction_policy_guard(), mda.extraction_field_guard() TO mda_authenticated, mda_service, mda_review;     -- trigger functions (see 0002)
GRANT CREATE ON SCHEMA mda TO mda_queue;
ALTER FUNCTION mda.extraction_policy_guard() OWNER TO mda_queue;
REVOKE CREATE ON SCHEMA mda FROM mda_queue;
