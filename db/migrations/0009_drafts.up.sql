-- 0009 chase drafts and authenticated approval (M6). A draft is built from one checklist snapshot (its missing items only) and every edit is a NEW
-- immutable version. The database computes the hash of exactly what would be sent (recipient, subject, body), so an approval binds to that hash.
-- One decision (approve or reject) per draft version. An approval is usable only while it is still current; the API checks that (latest version,
-- same checklist version, same contact address, approver still a reviewer or admin) every time, and an export records which approval it used.
-- Nothing in this migration, or anywhere in M6, sends a message.

CREATE TABLE mda.chase_drafts (
  id               uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  tenant_id        uuid NOT NULL REFERENCES mda.tenants(id),
  job_id           uuid NOT NULL,
  version          integer NOT NULL CHECK (version BETWEEN 1 AND 10000),
  based_on         uuid,
  snapshot_id      uuid NOT NULL,
  checklist_version text NOT NULL CHECK (checklist_version ~ '^[0-9a-f]{64}$'),
  recipient        text NOT NULL CHECK (length(recipient) <= 254 AND position('@' IN recipient) > 1 AND recipient !~ '[[:cntrl:][:space:]]'),
  subject          text NOT NULL CHECK (length(btrim(subject)) BETWEEN 3 AND 200 AND subject !~ '[[:cntrl:]]'),
  body             text NOT NULL CHECK (length(btrim(body)) BETWEEN 10 AND 10000 AND body !~ '[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]'),
  message_sha256   text NOT NULL CHECK (message_sha256 ~ '^[0-9a-f]{64}$'),
  items            jsonb NOT NULL CHECK (jsonb_typeof(items) = 'array' AND jsonb_array_length(items) BETWEEN 1 AND 50),
  origin           text NOT NULL CHECK (origin IN ('generated','edited')),
  created_at timestamptz NOT NULL, created_by uuid NOT NULL REFERENCES mda.users(id),
  updated_at timestamptz NOT NULL, updated_by uuid NOT NULL REFERENCES mda.users(id),
  UNIQUE (tenant_id, id),
  UNIQUE (tenant_id, job_id, version),
  FOREIGN KEY (tenant_id, job_id) REFERENCES mda.jobs (tenant_id, id),
  FOREIGN KEY (tenant_id, snapshot_id) REFERENCES mda.checklist_snapshots (tenant_id, id),
  FOREIGN KEY (tenant_id, based_on) REFERENCES mda.chase_drafts (tenant_id, id),
  CHECK ((origin = 'generated') = (based_on IS NULL))
);
CREATE FUNCTION mda.chase_draft_guard() RETURNS trigger LANGUAGE plpgsql AS $$           -- invoker: the writer must be able to see the job's drafts and snapshot
DECLARE latest integer; prev record; snap record;
BEGIN
  SELECT s.job_id, s.inputs_sha256 INTO snap FROM mda.checklist_snapshots s WHERE s.tenant_id = NEW.tenant_id AND s.id = NEW.snapshot_id;
  IF snap.job_id IS DISTINCT FROM NEW.job_id OR snap.inputs_sha256 IS DISTINCT FROM NEW.checklist_version THEN
    RAISE EXCEPTION 'a draft is built from a snapshot of its own job, and carries that snapshot''s checklist version' USING ERRCODE = '22023';
  END IF;
  SELECT max(d.version) INTO latest FROM mda.chase_drafts d WHERE d.tenant_id = NEW.tenant_id AND d.job_id = NEW.job_id;
  IF NEW.version <> coalesce(latest, 0) + 1 THEN RAISE EXCEPTION 'draft versions move by one (latest %, sent %)', latest, NEW.version USING ERRCODE = '40001'; END IF;
  IF NEW.origin = 'edited' THEN
    SELECT d.version, d.snapshot_id, d.checklist_version, d.recipient INTO prev FROM mda.chase_drafts d WHERE d.tenant_id = NEW.tenant_id AND d.id = NEW.based_on AND d.job_id = NEW.job_id;
    IF prev.version IS DISTINCT FROM latest THEN RAISE EXCEPTION 'an edit is made on the latest version' USING ERRCODE = '40001'; END IF;
    IF prev.recipient IS DISTINCT FROM NEW.recipient THEN RAISE EXCEPTION 'an edit cannot change the recipient' USING ERRCODE = '42501'; END IF;
  END IF;
  NEW.message_sha256 := encode(sha256(convert_to(NEW.recipient || E'\n' || NEW.subject || E'\n' || NEW.body, 'UTF8')), 'hex');
  RETURN NEW;
END $$;
CREATE TRIGGER chase_drafts_0_guard BEFORE INSERT ON mda.chase_drafts FOR EACH ROW EXECUTE FUNCTION mda.chase_draft_guard();

CREATE TABLE mda.draft_decisions (
  id                uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  tenant_id         uuid NOT NULL REFERENCES mda.tenants(id),
  job_id            uuid NOT NULL,
  draft_id          uuid NOT NULL,
  action            text NOT NULL CHECK (action IN ('approve','reject')),
  message_sha256    text NOT NULL CHECK (message_sha256 ~ '^[0-9a-f]{64}$'),
  recipient         text NOT NULL,
  checklist_version text NOT NULL CHECK (checklist_version ~ '^[0-9a-f]{64}$'),
  reason            text CHECK (reason IS NULL OR (length(btrim(reason)) BETWEEN 3 AND 500 AND reason !~ '[\x00-\x08\x0b\x0c\x0e-\x1f]')),
  created_at timestamptz NOT NULL, created_by uuid NOT NULL REFERENCES mda.users(id),
  updated_at timestamptz NOT NULL, updated_by uuid NOT NULL REFERENCES mda.users(id),
  UNIQUE (tenant_id, id),
  UNIQUE (tenant_id, draft_id),                                        -- one decision per draft version: a second approval is a conflict, not a second row
  FOREIGN KEY (tenant_id, job_id) REFERENCES mda.jobs (tenant_id, id),
  FOREIGN KEY (tenant_id, draft_id) REFERENCES mda.chase_drafts (tenant_id, id),
  CHECK (action <> 'reject' OR reason IS NOT NULL)
);
CREATE FUNCTION mda.draft_decision_guard() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE d record; latest integer;
BEGIN
  SELECT x.job_id, x.version, x.message_sha256, x.recipient, x.checklist_version INTO d FROM mda.chase_drafts x WHERE x.tenant_id = NEW.tenant_id AND x.id = NEW.draft_id;
  IF d.job_id IS DISTINCT FROM NEW.job_id THEN RAISE EXCEPTION 'no such draft for this job' USING ERRCODE = '22023'; END IF;
  SELECT max(x.version) INTO latest FROM mda.chase_drafts x WHERE x.tenant_id = NEW.tenant_id AND x.job_id = NEW.job_id;
  IF d.version <> latest THEN RAISE EXCEPTION 'only the latest draft version can be decided' USING ERRCODE = '40001'; END IF;
  IF NEW.message_sha256 <> d.message_sha256 OR NEW.recipient <> d.recipient OR NEW.checklist_version <> d.checklist_version THEN
    RAISE EXCEPTION 'a decision binds exactly the message, recipient and checklist version of the draft' USING ERRCODE = '40001';
  END IF;
  RETURN NEW;
END $$;
CREATE TRIGGER draft_decisions_0_guard BEFORE INSERT ON mda.draft_decisions FOR EACH ROW EXECUTE FUNCTION mda.draft_decision_guard();

CREATE TABLE mda.draft_exports (
  id          uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  tenant_id   uuid NOT NULL REFERENCES mda.tenants(id),
  job_id      uuid NOT NULL,
  draft_id    uuid NOT NULL,
  decision_id uuid NOT NULL,
  message_sha256 text NOT NULL CHECK (message_sha256 ~ '^[0-9a-f]{64}$'),
  created_at timestamptz NOT NULL, created_by uuid NOT NULL REFERENCES mda.users(id),
  updated_at timestamptz NOT NULL, updated_by uuid NOT NULL REFERENCES mda.users(id),
  UNIQUE (tenant_id, id),
  FOREIGN KEY (tenant_id, job_id) REFERENCES mda.jobs (tenant_id, id),
  FOREIGN KEY (tenant_id, draft_id) REFERENCES mda.chase_drafts (tenant_id, id),
  FOREIGN KEY (tenant_id, decision_id) REFERENCES mda.draft_decisions (tenant_id, id)
);
CREATE FUNCTION mda.draft_export_guard() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE k record;
BEGIN
  SELECT x.action, x.draft_id, x.message_sha256 INTO k FROM mda.draft_decisions x WHERE x.tenant_id = NEW.tenant_id AND x.id = NEW.decision_id;
  IF k.action IS DISTINCT FROM 'approve' OR k.draft_id IS DISTINCT FROM NEW.draft_id OR k.message_sha256 IS DISTINCT FROM NEW.message_sha256 THEN
    RAISE EXCEPTION 'only an approved message is exported, exactly as approved' USING ERRCODE = '42501';
  END IF;
  RETURN NEW;
END $$;
CREATE TRIGGER draft_exports_0_guard BEFORE INSERT ON mda.draft_exports FOR EACH ROW EXECUTE FUNCTION mda.draft_export_guard();

DO $$
DECLARE t text;
BEGIN
  FOREACH t IN ARRAY ARRAY['chase_drafts','draft_decisions','draft_exports'] LOOP
    EXECUTE format('CREATE TRIGGER %I BEFORE INSERT ON mda.%I FOR EACH ROW EXECUTE FUNCTION mda.stamp_actor()', t || '_stamp', t);
    EXECUTE format('CREATE TRIGGER %I BEFORE UPDATE OR DELETE OR TRUNCATE ON mda.%I FOR EACH STATEMENT EXECUTE FUNCTION mda.forbid_change()', t || '_immutable', t);
    EXECUTE format('CREATE TRIGGER %I AFTER INSERT ON mda.%I FOR EACH ROW EXECUTE FUNCTION mda.audit_row()', t || '_audit', t);
    EXECUTE format('ALTER TABLE mda.%I ENABLE ROW LEVEL SECURITY', t);
    EXECUTE format('ALTER TABLE mda.%I FORCE ROW LEVEL SECURITY', t);
    EXECUTE format('CREATE POLICY %I ON mda.%I FOR SELECT TO mda_authenticated USING (tenant_id = mda.current_tenant_id() AND mda.actor_role(tenant_id) IS NOT NULL)', t || '_staff_read', t);
    EXECUTE format('CREATE POLICY %I ON mda.%I FOR INSERT TO mda_authenticated WITH CHECK (tenant_id = mda.current_tenant_id() AND mda.actor_role(tenant_id) IN (''admin'',''reviewer''))', t || '_staff_insert', t);
    EXECUTE format('CREATE POLICY %I ON mda.%I FOR SELECT TO mda_service USING (tenant_id = mda.current_tenant_id() AND mda.actor_is_service())', t || '_service_read', t);
    EXECUTE format('GRANT SELECT ON mda.%I TO mda_authenticated, mda_service', t);
  END LOOP;
END $$;
CREATE INDEX chase_drafts_job_idx ON mda.chase_drafts (tenant_id, job_id, version DESC);
GRANT INSERT (tenant_id, job_id, version, based_on, snapshot_id, checklist_version, recipient, subject, body, items, origin) ON mda.chase_drafts TO mda_authenticated;
GRANT INSERT (tenant_id, job_id, draft_id, action, message_sha256, recipient, checklist_version, reason) ON mda.draft_decisions TO mda_authenticated;
GRANT INSERT (tenant_id, job_id, draft_id, decision_id, message_sha256) ON mda.draft_exports TO mda_authenticated;
GRANT EXECUTE ON FUNCTION mda.chase_draft_guard(), mda.draft_decision_guard(), mda.draft_export_guard() TO mda_authenticated, mda_service;     -- trigger functions (see 0002)
