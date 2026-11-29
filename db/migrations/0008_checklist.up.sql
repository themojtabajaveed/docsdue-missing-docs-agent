-- 0008 configurable checklist and missing-item decisions (M5). The decision itself is computed by deterministic Python (src/requirements/engine.py)
-- from the rows below; the database keeps the INPUTS (templates, the job's template, answered facts, evidence links, decisions, aliases, policy) and
-- the RESULTS (immutable, content-addressed snapshots). Every practitioner input is append-only history with a reason where one is required; the
-- latest row per key wins. Templates are immutable versions: a change is a new version, and decisions stay tied to the item definition they used.
-- Nothing here is tax advice, and nothing here sends anything.

-- ---------------------------------------------------------------- template versions (built-in when tenant_id is NULL, else a practice copy)
CREATE TABLE mda.requirement_templates (
  id                    uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  tenant_id             uuid REFERENCES mda.tenants(id),
  key                   text NOT NULL CHECK (key ~ '^[a-z][a-z0-9_]{1,39}$'),
  version               integer NOT NULL CHECK (version BETWEEN 1 AND 100000),
  title                 text NOT NULL CHECK (length(btrim(title)) BETWEEN 3 AND 120 AND title !~ '[[:cntrl:]]'),
  period_kind           text NOT NULL CHECK (period_kind IN ('uk_tax_year','vat_quarter','company_period')),
  supported_for_pilot   boolean NOT NULL,
  practitioner_reviewed boolean NOT NULL,
  content               jsonb NOT NULL CHECK (jsonb_typeof(content) = 'object' AND length(content::text) <= 200000),
  content_sha256        text NOT NULL CHECK (content_sha256 ~ '^[0-9a-f]{64}$'),
  based_on              uuid REFERENCES mda.requirement_templates(id),
  created_at timestamptz NOT NULL, created_by uuid NOT NULL REFERENCES mda.users(id),
  updated_at timestamptz NOT NULL, updated_by uuid NOT NULL REFERENCES mda.users(id),
  CHECK (content ->> 'key' = key AND content ->> 'period_kind' = period_kind AND content ->> 'title' = title),
  UNIQUE NULLS NOT DISTINCT (tenant_id, key, version),
  UNIQUE NULLS NOT DISTINCT (tenant_id, key, content_sha256)
);
CREATE TRIGGER requirement_templates_stamp BEFORE INSERT ON mda.requirement_templates FOR EACH ROW EXECUTE FUNCTION mda.stamp_actor();
CREATE TRIGGER requirement_templates_immutable BEFORE UPDATE OR DELETE OR TRUNCATE ON mda.requirement_templates FOR EACH STATEMENT EXECUTE FUNCTION mda.forbid_change();
CREATE TRIGGER requirement_templates_audit AFTER INSERT ON mda.requirement_templates FOR EACH ROW EXECUTE FUNCTION mda.audit_row();
ALTER TABLE mda.requirement_templates ENABLE ROW LEVEL SECURITY; ALTER TABLE mda.requirement_templates FORCE ROW LEVEL SECURITY;
CREATE POLICY requirement_templates_staff_read ON mda.requirement_templates FOR SELECT TO mda_authenticated
  USING (mda.current_tenant_id() IS NOT NULL AND mda.actor_role(mda.current_tenant_id()) IS NOT NULL AND (tenant_id IS NULL OR tenant_id = mda.current_tenant_id()));
CREATE POLICY requirement_templates_admin_insert ON mda.requirement_templates FOR INSERT TO mda_authenticated
  WITH CHECK (tenant_id = mda.current_tenant_id() AND mda.actor_role(tenant_id) = 'admin' AND NOT practitioner_reviewed);
CREATE POLICY requirement_templates_service_read ON mda.requirement_templates FOR SELECT TO mda_service
  USING (mda.actor_is_service() AND (tenant_id IS NULL OR tenant_id = mda.current_tenant_id()));
CREATE POLICY requirement_templates_operator_insert ON mda.requirement_templates FOR INSERT TO mda_service       -- built-ins: only the operator (system principal)
  WITH CHECK (tenant_id IS NULL AND mda.current_actor_id() = '00000000-0000-4000-8000-000000000001');
GRANT SELECT ON mda.requirement_templates TO mda_authenticated, mda_service;
GRANT INSERT (tenant_id, key, version, title, period_kind, supported_for_pilot, practitioner_reviewed, content, content_sha256, based_on)
  ON mda.requirement_templates TO mda_authenticated, mda_service;

-- ---------------------------------------------------------------- a job's checklist: which template version the job is pinned to
CREATE TABLE mda.job_checklists (
  id          uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  tenant_id   uuid NOT NULL REFERENCES mda.tenants(id),
  job_id      uuid NOT NULL,
  template_id uuid NOT NULL REFERENCES mda.requirement_templates(id),
  version     integer NOT NULL DEFAULT 1 CHECK (version >= 1),
  created_at timestamptz NOT NULL, created_by uuid NOT NULL REFERENCES mda.users(id),
  updated_at timestamptz NOT NULL, updated_by uuid NOT NULL REFERENCES mda.users(id),
  UNIQUE (tenant_id, id),
  UNIQUE (tenant_id, job_id),
  FOREIGN KEY (tenant_id, job_id) REFERENCES mda.jobs (tenant_id, id)
);
CREATE FUNCTION mda.job_checklist_guard() RETURNS trigger LANGUAGE plpgsql AS $$           -- invoker: the template must be visible to the writer
DECLARE tt uuid; found boolean;
BEGIN
  SELECT true, t.tenant_id INTO found, tt FROM mda.requirement_templates t WHERE t.id = NEW.template_id;
  IF NOT coalesce(found, false) OR (tt IS NOT NULL AND tt <> NEW.tenant_id) THEN
    RAISE EXCEPTION 'the template is not available to this practice' USING ERRCODE = '42501';
  END IF;
  IF TG_OP = 'INSERT' AND NEW.version <> 1 THEN RAISE EXCEPTION 'a checklist starts at version 1' USING ERRCODE = '42501'; END IF;
  IF TG_OP = 'UPDATE' AND NEW.version <> OLD.version + 1 THEN RAISE EXCEPTION 'checklist version must move by one' USING ERRCODE = '40001'; END IF;
  RETURN NEW;
END $$;
CREATE TRIGGER job_checklists_0_guard BEFORE INSERT OR UPDATE ON mda.job_checklists FOR EACH ROW EXECUTE FUNCTION mda.job_checklist_guard();
CREATE TRIGGER job_checklists_stamp BEFORE INSERT OR UPDATE ON mda.job_checklists FOR EACH ROW EXECUTE FUNCTION mda.stamp_actor('tenant_id','job_id');
CREATE TRIGGER job_checklists_no_delete BEFORE DELETE OR TRUNCATE ON mda.job_checklists FOR EACH STATEMENT EXECUTE FUNCTION mda.forbid_change();
CREATE TRIGGER job_checklists_audit AFTER INSERT OR UPDATE ON mda.job_checklists FOR EACH ROW EXECUTE FUNCTION mda.audit_row();

-- ---------------------------------------------------------------- append-only practitioner inputs (the latest row per key wins)
-- facts: answers to a template's questions (and 'nonstandard_period_reason'); value null = the answer was withdrawn
CREATE TABLE mda.job_facts (
  id         uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  seq        bigint GENERATED ALWAYS AS IDENTITY,
  tenant_id  uuid NOT NULL REFERENCES mda.tenants(id),
  job_id     uuid NOT NULL,
  key        text NOT NULL CHECK (key ~ '^[a-z][a-z0-9_]{1,39}$'),
  value      jsonb CHECK (value IS NULL OR (jsonb_typeof(value) IN ('boolean','string','array') AND length(value::text) <= 2000)),
  reason     text CHECK (reason IS NULL OR (length(btrim(reason)) BETWEEN 3 AND 500 AND reason !~ '[\x00-\x08\x0b\x0c\x0e-\x1f]')),
  created_at timestamptz NOT NULL, created_by uuid NOT NULL REFERENCES mda.users(id),
  updated_at timestamptz NOT NULL, updated_by uuid NOT NULL REFERENCES mda.users(id),
  UNIQUE (tenant_id, id),
  FOREIGN KEY (tenant_id, job_id) REFERENCES mda.jobs (tenant_id, id)
);
CREATE INDEX job_facts_job_idx ON mda.job_facts (tenant_id, job_id, key, seq);

-- evidence links: a person accepts or rejects one document for one item (a coverage item's account form is 'item@account')
CREATE TABLE mda.evidence_links (
  id           uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  seq          bigint GENERATED ALWAYS AS IDENTITY,
  tenant_id    uuid NOT NULL REFERENCES mda.tenants(id),
  job_id       uuid NOT NULL,
  item_key     text NOT NULL CHECK (item_key ~ '^[a-z][a-z0-9_]{1,39}(@[a-z0-9_]{1,40})?$'),
  upload_id    uuid NOT NULL,
  action       text NOT NULL CHECK (action IN ('accept','reject')),
  item_sha256  text NOT NULL CHECK (item_sha256 ~ '^[0-9a-f]{64}$'),
  reason       text NOT NULL CHECK (length(btrim(reason)) BETWEEN 3 AND 500 AND reason !~ '[\x00-\x08\x0b\x0c\x0e-\x1f]'),
  created_at timestamptz NOT NULL, created_by uuid NOT NULL REFERENCES mda.users(id),
  updated_at timestamptz NOT NULL, updated_by uuid NOT NULL REFERENCES mda.users(id),
  UNIQUE (tenant_id, id),
  FOREIGN KEY (tenant_id, job_id) REFERENCES mda.jobs (tenant_id, id),
  FOREIGN KEY (tenant_id, upload_id) REFERENCES mda.uploads (tenant_id, id)
);
CREATE INDEX evidence_links_job_idx ON mda.evidence_links (tenant_id, job_id, seq);

-- decisions: not applicable / waive / confirm a set complete / reopen. A reason is always required.
CREATE TABLE mda.requirement_decisions (
  id           uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  seq          bigint GENERATED ALWAYS AS IDENTITY,
  tenant_id    uuid NOT NULL REFERENCES mda.tenants(id),
  job_id       uuid NOT NULL,
  item_key     text NOT NULL CHECK (item_key ~ '^[a-z][a-z0-9_]{1,39}(@[a-z0-9_]{1,40})?$'),
  action       text NOT NULL CHECK (action IN ('not_applicable','waive','confirm_set_complete','reopen')),
  item_sha256  text NOT NULL CHECK (item_sha256 ~ '^[0-9a-f]{64}$'),
  reason       text NOT NULL CHECK (length(btrim(reason)) BETWEEN 3 AND 500 AND reason !~ '[\x00-\x08\x0b\x0c\x0e-\x1f]'),
  created_at timestamptz NOT NULL, created_by uuid NOT NULL REFERENCES mda.users(id),
  updated_at timestamptz NOT NULL, updated_by uuid NOT NULL REFERENCES mda.users(id),
  UNIQUE (tenant_id, id),
  FOREIGN KEY (tenant_id, job_id) REFERENCES mda.jobs (tenant_id, id)
);
CREATE INDEX requirement_decisions_job_idx ON mda.requirement_decisions (tenant_id, job_id, seq);

-- manual items: something extra the practice requests for this job; a person links its evidence (never matched automatically)
CREATE TABLE mda.job_manual_items (
  id         uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  tenant_id  uuid NOT NULL REFERENCES mda.tenants(id),
  job_id     uuid NOT NULL,
  item_key   text NOT NULL CHECK (item_key ~ '^manual_[a-z0-9_]{1,32}$'),
  label      text NOT NULL CHECK (length(btrim(label)) BETWEEN 3 AND 120 AND label !~ '[[:cntrl:]]'),
  request    text NOT NULL CHECK (length(btrim(request)) BETWEEN 5 AND 300 AND request !~ '[[:cntrl:]{}]'),
  severity   text NOT NULL DEFAULT 'blocker' CHECK (severity IN ('blocker','warning')),
  reason     text NOT NULL CHECK (length(btrim(reason)) BETWEEN 3 AND 500 AND reason !~ '[\x00-\x08\x0b\x0c\x0e-\x1f]'),
  created_at timestamptz NOT NULL, created_by uuid NOT NULL REFERENCES mda.users(id),
  updated_at timestamptz NOT NULL, updated_by uuid NOT NULL REFERENCES mda.users(id),
  UNIQUE (tenant_id, id),
  UNIQUE (tenant_id, job_id, item_key),
  FOREIGN KEY (tenant_id, job_id) REFERENCES mda.jobs (tenant_id, id)
);

-- a link's document must belong to the same job
CREATE FUNCTION mda.evidence_link_guard() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE j uuid;
BEGIN
  SELECT u.job_id INTO j FROM mda.uploads u WHERE u.tenant_id = NEW.tenant_id AND u.id = NEW.upload_id;
  IF j IS DISTINCT FROM NEW.job_id THEN RAISE EXCEPTION 'the document is not part of this job' USING ERRCODE = '22023'; END IF;
  RETURN NEW;
END $$;
CREATE TRIGGER evidence_links_0_guard BEFORE INSERT ON mda.evidence_links FOR EACH ROW EXECUTE FUNCTION mda.evidence_link_guard();

DO $$
DECLARE t text;
BEGIN
  FOREACH t IN ARRAY ARRAY['job_facts','evidence_links','requirement_decisions','job_manual_items'] LOOP
    EXECUTE format('CREATE TRIGGER %I BEFORE INSERT ON mda.%I FOR EACH ROW EXECUTE FUNCTION mda.stamp_actor()', t || '_stamp', t);
    EXECUTE format('CREATE TRIGGER %I BEFORE UPDATE OR DELETE OR TRUNCATE ON mda.%I FOR EACH STATEMENT EXECUTE FUNCTION mda.forbid_change()', t || '_immutable', t);
    EXECUTE format('CREATE TRIGGER %I AFTER INSERT ON mda.%I FOR EACH ROW EXECUTE FUNCTION mda.audit_row()', t || '_audit', t);
  END LOOP;
  FOREACH t IN ARRAY ARRAY['job_checklists','job_facts','evidence_links','requirement_decisions','job_manual_items'] LOOP
    EXECUTE format('ALTER TABLE mda.%I ENABLE ROW LEVEL SECURITY', t);
    EXECUTE format('ALTER TABLE mda.%I FORCE ROW LEVEL SECURITY', t);
    EXECUTE format('CREATE POLICY %I ON mda.%I FOR SELECT TO mda_authenticated USING (tenant_id = mda.current_tenant_id() AND mda.actor_role(tenant_id) IS NOT NULL)', t || '_staff_read', t);
    EXECUTE format('CREATE POLICY %I ON mda.%I FOR INSERT TO mda_authenticated WITH CHECK (tenant_id = mda.current_tenant_id() AND mda.actor_role(tenant_id) IN (''admin'',''reviewer''))', t || '_staff_insert', t);
    EXECUTE format('CREATE POLICY %I ON mda.%I FOR SELECT TO mda_service USING (tenant_id = mda.current_tenant_id() AND mda.actor_is_service())', t || '_service_read', t);
    EXECUTE format('GRANT SELECT ON mda.%I TO mda_authenticated, mda_service', t);
  END LOOP;
END $$;
CREATE POLICY job_checklists_staff_update ON mda.job_checklists FOR UPDATE TO mda_authenticated
  USING (tenant_id = mda.current_tenant_id() AND mda.actor_role(tenant_id) IN ('admin','reviewer'))
  WITH CHECK (tenant_id = mda.current_tenant_id() AND mda.actor_role(tenant_id) IN ('admin','reviewer'));
GRANT INSERT (tenant_id, job_id, template_id) ON mda.job_checklists TO mda_authenticated;
GRANT UPDATE (template_id, version) ON mda.job_checklists TO mda_authenticated;
GRANT INSERT (tenant_id, job_id, key, value, reason) ON mda.job_facts TO mda_authenticated;
GRANT INSERT (tenant_id, job_id, item_key, upload_id, action, item_sha256, reason) ON mda.evidence_links TO mda_authenticated;
GRANT INSERT (tenant_id, job_id, item_key, action, item_sha256, reason) ON mda.requirement_decisions TO mda_authenticated;
GRANT INSERT (tenant_id, job_id, item_key, label, request, severity, reason) ON mda.job_manual_items TO mda_authenticated;

-- ---------------------------------------------------------------- client aliases (decision 5): names a document may use for the client
CREATE TABLE mda.client_aliases (
  id         uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  tenant_id  uuid NOT NULL REFERENCES mda.tenants(id),
  client_id  uuid NOT NULL,
  alias      text NOT NULL CHECK (length(btrim(alias)) BETWEEN 2 AND 200 AND alias !~ '[[:cntrl:]]'),
  revoked_at timestamptz,
  created_at timestamptz NOT NULL, created_by uuid NOT NULL REFERENCES mda.users(id),
  updated_at timestamptz NOT NULL, updated_by uuid NOT NULL REFERENCES mda.users(id),
  UNIQUE (tenant_id, id),
  FOREIGN KEY (tenant_id, client_id) REFERENCES mda.clients (tenant_id, id)
);
CREATE UNIQUE INDEX client_aliases_active_key ON mda.client_aliases (tenant_id, client_id, lower(alias)) WHERE revoked_at IS NULL;
CREATE FUNCTION mda.client_alias_guard() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  IF TG_OP = 'INSERT' AND NEW.revoked_at IS NOT NULL THEN RAISE EXCEPTION 'an alias is created active' USING ERRCODE = '42501'; END IF;
  IF TG_OP = 'UPDATE' AND (OLD.revoked_at IS NOT NULL OR NEW.revoked_at IS NULL OR NEW.alias IS DISTINCT FROM OLD.alias) THEN
    RAISE EXCEPTION 'an alias can only be revoked, once' USING ERRCODE = '42501';
  END IF;
  RETURN NEW;
END $$;
CREATE TRIGGER client_aliases_0_guard BEFORE INSERT OR UPDATE ON mda.client_aliases FOR EACH ROW EXECUTE FUNCTION mda.client_alias_guard();
CREATE TRIGGER client_aliases_stamp BEFORE INSERT OR UPDATE ON mda.client_aliases FOR EACH ROW EXECUTE FUNCTION mda.stamp_actor('tenant_id','client_id','alias');
CREATE TRIGGER client_aliases_no_delete BEFORE DELETE OR TRUNCATE ON mda.client_aliases FOR EACH STATEMENT EXECUTE FUNCTION mda.forbid_change();
CREATE TRIGGER client_aliases_audit AFTER INSERT OR UPDATE ON mda.client_aliases FOR EACH ROW EXECUTE FUNCTION mda.audit_row();
ALTER TABLE mda.client_aliases ENABLE ROW LEVEL SECURITY; ALTER TABLE mda.client_aliases FORCE ROW LEVEL SECURITY;
CREATE POLICY client_aliases_staff_read ON mda.client_aliases FOR SELECT TO mda_authenticated USING (tenant_id = mda.current_tenant_id() AND mda.actor_role(tenant_id) IS NOT NULL);
CREATE POLICY client_aliases_admin_insert ON mda.client_aliases FOR INSERT TO mda_authenticated WITH CHECK (tenant_id = mda.current_tenant_id() AND mda.actor_role(tenant_id) = 'admin');
CREATE POLICY client_aliases_admin_update ON mda.client_aliases FOR UPDATE TO mda_authenticated
  USING (tenant_id = mda.current_tenant_id() AND mda.actor_role(tenant_id) = 'admin') WITH CHECK (tenant_id = mda.current_tenant_id() AND mda.actor_role(tenant_id) = 'admin');
CREATE POLICY client_aliases_service_read ON mda.client_aliases FOR SELECT TO mda_service USING (tenant_id = mda.current_tenant_id() AND mda.actor_is_service());
GRANT SELECT ON mda.client_aliases TO mda_authenticated, mda_service;
GRANT INSERT (tenant_id, client_id, alias) ON mda.client_aliases TO mda_authenticated;
GRANT UPDATE (revoked_at) ON mda.client_aliases TO mda_authenticated;

-- ---------------------------------------------------------------- the practice's acceptance policy (decision 2): a person accepts unless an admin turns this on
CREATE TABLE mda.tenant_checklist_policy (
  tenant_id   uuid PRIMARY KEY REFERENCES mda.tenants(id),
  auto_accept boolean NOT NULL DEFAULT false,
  reason      text NOT NULL CHECK (length(btrim(reason)) BETWEEN 3 AND 500 AND reason !~ '[\x00-\x08\x0b\x0c\x0e-\x1f]'),
  version     integer NOT NULL DEFAULT 1 CHECK (version >= 1),
  created_at timestamptz NOT NULL, created_by uuid NOT NULL REFERENCES mda.users(id),
  updated_at timestamptz NOT NULL, updated_by uuid NOT NULL REFERENCES mda.users(id)
);
CREATE FUNCTION mda.checklist_policy_guard() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  IF TG_OP = 'INSERT' AND NEW.version <> 1 THEN RAISE EXCEPTION 'a policy starts at version 1' USING ERRCODE = '42501'; END IF;
  IF TG_OP = 'UPDATE' AND NEW.version <> OLD.version + 1 THEN RAISE EXCEPTION 'policy version must move by one' USING ERRCODE = '40001'; END IF;
  RETURN NEW;
END $$;
CREATE TRIGGER tenant_checklist_policy_0_guard BEFORE INSERT OR UPDATE ON mda.tenant_checklist_policy FOR EACH ROW EXECUTE FUNCTION mda.checklist_policy_guard();
CREATE TRIGGER tenant_checklist_policy_stamp BEFORE INSERT OR UPDATE ON mda.tenant_checklist_policy FOR EACH ROW EXECUTE FUNCTION mda.stamp_actor('tenant_id');
CREATE TRIGGER tenant_checklist_policy_no_delete BEFORE DELETE OR TRUNCATE ON mda.tenant_checklist_policy FOR EACH STATEMENT EXECUTE FUNCTION mda.forbid_change();
CREATE TRIGGER tenant_checklist_policy_audit AFTER INSERT OR UPDATE ON mda.tenant_checklist_policy FOR EACH ROW EXECUTE FUNCTION mda.audit_row();
ALTER TABLE mda.tenant_checklist_policy ENABLE ROW LEVEL SECURITY; ALTER TABLE mda.tenant_checklist_policy FORCE ROW LEVEL SECURITY;
CREATE POLICY tenant_checklist_policy_staff_read ON mda.tenant_checklist_policy FOR SELECT TO mda_authenticated USING (tenant_id = mda.current_tenant_id() AND mda.actor_role(tenant_id) IS NOT NULL);
CREATE POLICY tenant_checklist_policy_admin_insert ON mda.tenant_checklist_policy FOR INSERT TO mda_authenticated WITH CHECK (tenant_id = mda.current_tenant_id() AND mda.actor_role(tenant_id) = 'admin');
CREATE POLICY tenant_checklist_policy_admin_update ON mda.tenant_checklist_policy FOR UPDATE TO mda_authenticated
  USING (tenant_id = mda.current_tenant_id() AND mda.actor_role(tenant_id) = 'admin') WITH CHECK (tenant_id = mda.current_tenant_id() AND mda.actor_role(tenant_id) = 'admin');
CREATE POLICY tenant_checklist_policy_service_read ON mda.tenant_checklist_policy FOR SELECT TO mda_service USING (tenant_id = mda.current_tenant_id() AND mda.actor_is_service());
GRANT SELECT ON mda.tenant_checklist_policy TO mda_authenticated, mda_service;
GRANT INSERT (tenant_id, auto_accept, reason) ON mda.tenant_checklist_policy TO mda_authenticated;
GRANT UPDATE (auto_accept, reason, version) ON mda.tenant_checklist_policy TO mda_authenticated;

-- ---------------------------------------------------------------- snapshots: the computed checklist, immutable and content-addressed by its inputs
-- The engine is a pure function of its inputs, so a snapshot whose inputs hash equals the current inputs hash IS the current checklist; any change
-- to any input (a document read, a review, a decision, a fact, a template version, the period, an alias, the policy) gives a new hash, so a stale
-- result is never served. Later approvals (M6) bind to a snapshot id.
CREATE TABLE mda.checklist_snapshots (
  id              uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  tenant_id       uuid NOT NULL REFERENCES mda.tenants(id),
  job_id          uuid NOT NULL,
  template_id     uuid NOT NULL REFERENCES mda.requirement_templates(id),
  template_sha256 text NOT NULL CHECK (template_sha256 ~ '^[0-9a-f]{64}$'),
  engine_version  text NOT NULL CHECK (engine_version ~ '^[a-z0-9.]{1,20}$'),
  inputs_sha256   text NOT NULL CHECK (inputs_sha256 ~ '^[0-9a-f]{64}$'),
  result          jsonb NOT NULL CHECK (jsonb_typeof(result) = 'object' AND length(result::text) <= 2000000),
  created_at timestamptz NOT NULL, created_by uuid NOT NULL REFERENCES mda.users(id),
  updated_at timestamptz NOT NULL, updated_by uuid NOT NULL REFERENCES mda.users(id),
  UNIQUE (tenant_id, id),
  UNIQUE (tenant_id, job_id, inputs_sha256),
  FOREIGN KEY (tenant_id, job_id) REFERENCES mda.jobs (tenant_id, id)
);
CREATE INDEX checklist_snapshots_job_idx ON mda.checklist_snapshots (tenant_id, job_id, created_at DESC);
CREATE TRIGGER checklist_snapshots_stamp BEFORE INSERT ON mda.checklist_snapshots FOR EACH ROW EXECUTE FUNCTION mda.stamp_actor();
CREATE TRIGGER checklist_snapshots_immutable BEFORE UPDATE OR DELETE OR TRUNCATE ON mda.checklist_snapshots FOR EACH STATEMENT EXECUTE FUNCTION mda.forbid_change();
ALTER TABLE mda.checklist_snapshots ENABLE ROW LEVEL SECURITY; ALTER TABLE mda.checklist_snapshots FORCE ROW LEVEL SECURITY;
CREATE POLICY checklist_snapshots_staff_read ON mda.checklist_snapshots FOR SELECT TO mda_authenticated USING (tenant_id = mda.current_tenant_id() AND mda.actor_role(tenant_id) IS NOT NULL);
CREATE POLICY checklist_snapshots_staff_insert ON mda.checklist_snapshots FOR INSERT TO mda_authenticated WITH CHECK (tenant_id = mda.current_tenant_id() AND mda.actor_role(tenant_id) IN ('admin','reviewer'));
CREATE POLICY checklist_snapshots_service_read ON mda.checklist_snapshots FOR SELECT TO mda_service USING (tenant_id = mda.current_tenant_id() AND mda.actor_is_service());
CREATE POLICY checklist_snapshots_service_insert ON mda.checklist_snapshots FOR INSERT TO mda_service WITH CHECK (tenant_id = mda.current_tenant_id() AND mda.actor_is_service());
GRANT SELECT ON mda.checklist_snapshots TO mda_authenticated, mda_service;
GRANT INSERT (tenant_id, job_id, template_id, template_sha256, engine_version, inputs_sha256, result) ON mda.checklist_snapshots TO mda_authenticated, mda_service;

GRANT EXECUTE ON FUNCTION mda.job_checklist_guard(), mda.evidence_link_guard(), mda.client_alias_guard(), mda.checklist_policy_guard() TO mda_authenticated, mda_service;     -- trigger functions (see 0002)
