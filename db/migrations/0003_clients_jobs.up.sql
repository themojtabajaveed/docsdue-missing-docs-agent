-- 0003 clients and jobs: every row carries tenant_id; composite foreign keys make a cross-tenant reference impossible even for the owner.
CREATE TABLE mda.clients (
  id            uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  tenant_id     uuid NOT NULL REFERENCES mda.tenants(id),
  name          text NOT NULL CHECK (btrim(name) <> '' AND length(name) <= 200 AND name !~ '[[:cntrl:]]'),
  reference     text CHECK (reference IS NULL OR (btrim(reference) <> '' AND length(reference) <= 50 AND reference !~ '[[:cntrl:]]')),
  contact_email text CHECK (contact_email IS NULL OR (length(contact_email) <= 254 AND position('@' IN contact_email) > 1 AND contact_email !~ '[[:cntrl:][:space:]]')),
  created_at timestamptz NOT NULL, created_by uuid NOT NULL REFERENCES mda.users(id),
  updated_at timestamptz NOT NULL, updated_by uuid NOT NULL REFERENCES mda.users(id),
  UNIQUE (tenant_id, id)
);
CREATE UNIQUE INDEX clients_reference_key ON mda.clients (tenant_id, lower(reference)) WHERE reference IS NOT NULL;
CREATE INDEX clients_tenant_name_idx ON mda.clients (tenant_id, lower(name));

CREATE TABLE mda.jobs (
  id           uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  tenant_id    uuid NOT NULL REFERENCES mda.tenants(id),
  client_id    uuid NOT NULL,
  title        text NOT NULL CHECK (btrim(title) <> '' AND length(title) <= 200 AND title !~ '[[:cntrl:]]'),
  period_start date NOT NULL,
  period_end   date NOT NULL,
  status       text NOT NULL DEFAULT 'draft' CHECK (status IN ('draft','open','closed')),
  created_at timestamptz NOT NULL, created_by uuid NOT NULL REFERENCES mda.users(id),
  updated_at timestamptz NOT NULL, updated_by uuid NOT NULL REFERENCES mda.users(id),
  CHECK (period_end >= period_start),
  UNIQUE (tenant_id, id),
  FOREIGN KEY (tenant_id, client_id) REFERENCES mda.clients (tenant_id, id)
);
CREATE INDEX jobs_tenant_client_idx ON mda.jobs (tenant_id, client_id);
CREATE INDEX jobs_tenant_title_idx ON mda.jobs (tenant_id, lower(title));

DO $$
DECLARE t text;
BEGIN
  FOREACH t IN ARRAY ARRAY['clients','jobs'] LOOP
    EXECUTE format('CREATE TRIGGER %I BEFORE INSERT OR UPDATE ON mda.%I FOR EACH ROW EXECUTE FUNCTION mda.stamp_actor(%L)', t || '_stamp', t, 'tenant_id');
    EXECUTE format('CREATE TRIGGER %I BEFORE DELETE OR TRUNCATE ON mda.%I FOR EACH STATEMENT EXECUTE FUNCTION mda.forbid_change()', t || '_no_delete', t);
    EXECUTE format('CREATE TRIGGER %I AFTER INSERT OR UPDATE ON mda.%I FOR EACH ROW EXECUTE FUNCTION mda.audit_row()', t || '_audit', t);
    EXECUTE format('ALTER TABLE mda.%I ENABLE ROW LEVEL SECURITY', t);
    EXECUTE format('ALTER TABLE mda.%I FORCE ROW LEVEL SECURITY', t);
    -- staff: any active role reads; admin and reviewer write; the row must belong to the tenant named in the request context
    EXECUTE format('CREATE POLICY %I ON mda.%I FOR SELECT TO mda_authenticated USING (tenant_id = mda.current_tenant_id() AND mda.actor_role(tenant_id) IS NOT NULL)', t || '_staff_read', t);
    EXECUTE format('CREATE POLICY %I ON mda.%I FOR INSERT TO mda_authenticated WITH CHECK (tenant_id = mda.current_tenant_id() AND mda.actor_role(tenant_id) IN (''admin'',''reviewer''))', t || '_staff_insert', t);
    EXECUTE format('CREATE POLICY %I ON mda.%I FOR UPDATE TO mda_authenticated USING (tenant_id = mda.current_tenant_id() AND mda.actor_role(tenant_id) IN (''admin'',''reviewer'')) WITH CHECK (tenant_id = mda.current_tenant_id() AND mda.actor_role(tenant_id) IN (''admin'',''reviewer''))', t || '_staff_update', t);
    -- internal service: only as a registered service user, only inside the tenant named in the request context
    EXECUTE format('CREATE POLICY %I ON mda.%I FOR SELECT TO mda_service USING (tenant_id = mda.current_tenant_id() AND mda.actor_is_service())', t || '_service_read', t);
    EXECUTE format('CREATE POLICY %I ON mda.%I FOR INSERT TO mda_service WITH CHECK (tenant_id = mda.current_tenant_id() AND mda.actor_is_service())', t || '_service_insert', t);
    EXECUTE format('CREATE POLICY %I ON mda.%I FOR UPDATE TO mda_service USING (tenant_id = mda.current_tenant_id() AND mda.actor_is_service()) WITH CHECK (tenant_id = mda.current_tenant_id() AND mda.actor_is_service())', t || '_service_update', t);
    EXECUTE format('GRANT SELECT, INSERT ON mda.%I TO mda_authenticated, mda_service', t);
  END LOOP;
END $$;
GRANT UPDATE (name, reference, contact_email) ON mda.clients TO mda_authenticated, mda_service;
GRANT UPDATE (title, period_start, period_end, status) ON mda.jobs TO mda_authenticated, mda_service;
