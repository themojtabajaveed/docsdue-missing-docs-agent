-- 0004 storage objects: metadata rows for files kept in PRIVATE object storage. The object key is derived from tenant and row id and
-- enforced by a CHECK, so a row can never point at another tenant's key. Rows are immutable once written (no UPDATE privilege).
-- Uploads are refused by the database itself on a production deployment (real intake validation arrives in M3), whoever the caller is.
CREATE TABLE mda.storage_objects (
  id           uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  tenant_id    uuid NOT NULL REFERENCES mda.tenants(id),
  job_id       uuid NOT NULL,
  object_key   text NOT NULL UNIQUE,
  filename     text NOT NULL CHECK (btrim(filename) <> '' AND length(filename) <= 255 AND filename !~ '[[:cntrl:]/\\]'),
  content_type text NOT NULL CHECK (length(content_type) <= 127 AND content_type ~ '^[a-z0-9][a-z0-9!#$&^_.+-]*/[a-z0-9][a-z0-9!#$&^_.+-]*$'),
  size_bytes   bigint NOT NULL CHECK (size_bytes BETWEEN 0 AND 20971520),
  sha256       text NOT NULL CHECK (sha256 ~ '^[0-9a-f]{64}$'),
  created_at timestamptz NOT NULL, created_by uuid NOT NULL REFERENCES mda.users(id),
  updated_at timestamptz NOT NULL, updated_by uuid NOT NULL REFERENCES mda.users(id),
  CHECK (object_key = tenant_id::text || '/' || id::text),
  UNIQUE (tenant_id, id),
  FOREIGN KEY (tenant_id, job_id) REFERENCES mda.jobs (tenant_id, id)
);
CREATE INDEX storage_objects_job_idx ON mda.storage_objects (tenant_id, job_id);
CREATE FUNCTION mda.refuse_upload_in_production() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  IF mda.current_environment() IS DISTINCT FROM 'demo' AND mda.current_environment() IS DISTINCT FROM 'staging' THEN
    RAISE EXCEPTION 'uploads are disabled on this deployment (environment: %)', coalesce(mda.current_environment(), 'undeclared') USING ERRCODE = '42501';
  END IF;
  RETURN NEW;
END $$;
CREATE TRIGGER storage_objects_0_no_upload_in_production BEFORE INSERT ON mda.storage_objects FOR EACH ROW EXECUTE FUNCTION mda.refuse_upload_in_production();
CREATE TRIGGER storage_objects_stamp BEFORE INSERT OR UPDATE ON mda.storage_objects FOR EACH ROW EXECUTE FUNCTION mda.stamp_actor('tenant_id','job_id','object_key');
CREATE TRIGGER storage_objects_no_delete BEFORE DELETE OR TRUNCATE ON mda.storage_objects FOR EACH STATEMENT EXECUTE FUNCTION mda.forbid_change();
CREATE TRIGGER storage_objects_audit AFTER INSERT OR UPDATE ON mda.storage_objects FOR EACH ROW EXECUTE FUNCTION mda.audit_row();
ALTER TABLE mda.storage_objects ENABLE ROW LEVEL SECURITY; ALTER TABLE mda.storage_objects FORCE ROW LEVEL SECURITY;
CREATE POLICY storage_objects_staff_read ON mda.storage_objects FOR SELECT TO mda_authenticated USING (tenant_id = mda.current_tenant_id() AND mda.actor_role(tenant_id) IS NOT NULL);
CREATE POLICY storage_objects_staff_insert ON mda.storage_objects FOR INSERT TO mda_authenticated WITH CHECK (tenant_id = mda.current_tenant_id() AND mda.actor_role(tenant_id) IN ('admin','reviewer'));
CREATE POLICY storage_objects_service_read ON mda.storage_objects FOR SELECT TO mda_service USING (tenant_id = mda.current_tenant_id() AND mda.actor_is_service());
CREATE POLICY storage_objects_service_insert ON mda.storage_objects FOR INSERT TO mda_service WITH CHECK (tenant_id = mda.current_tenant_id() AND mda.actor_is_service());
GRANT SELECT, INSERT ON mda.storage_objects TO mda_authenticated, mda_service;

-- Download events: the audit wrapper checks that the object exists in the caller's tenant, using a narrow read right granted to the audit definer role only.
GRANT SELECT (id, tenant_id) ON mda.storage_objects TO mda_audit;
CREATE POLICY storage_objects_audit_read ON mda.storage_objects FOR SELECT TO mda_audit USING (true);
CREATE FUNCTION mda.audit_download(p_object uuid) RETURNS bigint
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, mda AS $$
DECLARE tid uuid := mda.current_tenant_id(); id bigint;
BEGIN
  IF mda.current_actor_id() IS NULL THEN RAISE EXCEPTION 'audit event rejected: no actor' USING ERRCODE = '42501'; END IF;
  IF tid IS NULL OR mda.actor_role(tid) IS NULL THEN RAISE EXCEPTION 'audit event rejected: actor has no standing in this tenant' USING ERRCODE = '42501'; END IF;
  IF NOT EXISTS (SELECT 1 FROM mda.storage_objects o WHERE o.tenant_id = tid AND o.id = p_object) THEN
    RAISE EXCEPTION 'audit event rejected: no such object in this tenant' USING ERRCODE = '42501';
  END IF;
  INSERT INTO mda.audit_events (tenant_id, actor_id, action, entity_type, entity_id, detail, source)
  VALUES (tid, mda.current_actor_id(), 'object.download', 'storage_objects', p_object, '{}'::jsonb, 'api') RETURNING audit_events.id INTO id;
  RETURN id;
END $$;
GRANT EXECUTE ON FUNCTION mda.audit_download(uuid) TO mda_authenticated, mda_service;
GRANT CREATE ON SCHEMA mda TO mda_audit;
ALTER FUNCTION mda.audit_download(uuid) OWNER TO mda_audit;
REVOKE CREATE ON SCHEMA mda FROM mda_audit;
