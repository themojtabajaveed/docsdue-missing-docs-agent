-- 0001 identity: schema, request-context helpers, deployment environment, users, tenants, memberships, row-level security.
-- Runs as mda_owner (the runner does SET ROLE). Roles must already exist (python -m mdb.roles provision).
DO $$
DECLARE r text;
BEGIN
  FOREACH r IN ARRAY ARRAY['mda_owner','mda_authenticator','mda_authenticated','mda_anon','mda_service','mda_policy','mda_audit'] LOOP
    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = r) THEN
      RAISE EXCEPTION 'role % does not exist: run "python -m mdb.roles provision" before migrating', r;
    END IF;
    IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = r AND (rolsuper OR rolbypassrls OR rolcreaterole OR rolcreatedb)) THEN
      RAISE EXCEPTION 'role % has superuser/bypassrls/createrole/createdb: refusing to migrate', r;
    END IF;
  END LOOP;
END $$;

CREATE SCHEMA mda AUTHORIZATION mda_owner;
REVOKE ALL ON SCHEMA mda FROM PUBLIC;
-- PostgreSQL grants EXECUTE on new functions to PUBLIC unless the owner's default privileges say otherwise (the form without IN SCHEMA is the one that removes that default).
ALTER DEFAULT PRIVILEGES FOR ROLE mda_owner REVOKE EXECUTE ON FUNCTIONS FROM PUBLIC;
GRANT USAGE ON SCHEMA mda TO mda_authenticated, mda_service, mda_policy, mda_audit;

-- ---------------------------------------------------------------- request context (set per transaction by the API with set_config(..., true))
CREATE FUNCTION mda.current_actor_id()  RETURNS uuid        LANGUAGE sql STABLE AS $$ SELECT NULLIF(current_setting('app.actor_id', true), '')::uuid $$;
CREATE FUNCTION mda.current_tenant_id() RETURNS uuid        LANGUAGE sql STABLE AS $$ SELECT NULLIF(current_setting('app.tenant_id', true), '')::uuid $$;
CREATE FUNCTION mda.current_mfa()       RETURNS boolean     LANGUAGE sql STABLE AS $$ SELECT COALESCE(current_setting('app.mfa', true) = 'true', false) $$;
CREATE FUNCTION mda.current_token_iat() RETURNS timestamptz LANGUAGE sql STABLE AS $$ SELECT to_timestamp(NULLIF(current_setting('app.token_iat', true), '')::double precision) $$;

-- ---------------------------------------------------------------- generic triggers
CREATE FUNCTION mda.forbid_change() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  RAISE EXCEPTION '% on %.% is not permitted (append-only / immutable)', TG_OP, TG_TABLE_SCHEMA, TG_TABLE_NAME USING ERRCODE = '42501';
END $$;

-- Every row write must name an authenticated actor. created_*/updated_* come from the session, never from the caller's payload.
-- TG_ARGV lists columns that may never change after insert (e.g. tenant_id).
CREATE FUNCTION mda.stamp_actor() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE a uuid := mda.current_actor_id(); c text; n jsonb := to_jsonb(NEW); o jsonb;
BEGIN
  IF a IS NULL THEN
    RAISE EXCEPTION 'write to %.% rejected: no actor in the request context', TG_TABLE_SCHEMA, TG_TABLE_NAME USING ERRCODE = '42501';
  END IF;
  IF TG_OP = 'INSERT' THEN
    NEW.created_at := now(); NEW.created_by := a; NEW.updated_at := now(); NEW.updated_by := a;
  ELSE
    o := to_jsonb(OLD);
    FOREACH c IN ARRAY ARRAY['id','created_at','created_by'] || TG_ARGV LOOP
      IF n -> c IS DISTINCT FROM o -> c THEN
        RAISE EXCEPTION 'column %.% is immutable', TG_TABLE_NAME, c USING ERRCODE = '42501';
      END IF;
    END LOOP;
    NEW.updated_at := now(); NEW.updated_by := a;
  END IF;
  RETURN NEW;
END $$;

-- ---------------------------------------------------------------- deployment environment (declared once, never changed)
CREATE TABLE mda.deployment (
  singleton   boolean PRIMARY KEY DEFAULT true CHECK (singleton),
  environment text NOT NULL CHECK (environment IN ('demo','staging','production')),
  declared_at timestamptz NOT NULL DEFAULT now()
);
CREATE TRIGGER deployment_immutable BEFORE UPDATE OR DELETE ON mda.deployment FOR EACH ROW EXECUTE FUNCTION mda.forbid_change();
CREATE TRIGGER deployment_no_truncate BEFORE TRUNCATE ON mda.deployment FOR EACH STATEMENT EXECUTE FUNCTION mda.forbid_change();
ALTER TABLE mda.deployment ENABLE ROW LEVEL SECURITY; ALTER TABLE mda.deployment FORCE ROW LEVEL SECURITY;
CREATE POLICY deployment_read   ON mda.deployment FOR SELECT TO mda_owner, mda_authenticated, mda_service, mda_policy, mda_audit USING (true);
CREATE POLICY deployment_declare ON mda.deployment FOR INSERT TO mda_owner WITH CHECK (true);
CREATE FUNCTION mda.declare_environment(env text) RETURNS void LANGUAGE sql AS $$ INSERT INTO mda.deployment(environment) VALUES (env) $$;
CREATE FUNCTION mda.current_environment() RETURNS text LANGUAGE sql STABLE AS $$ SELECT environment FROM mda.deployment $$;

-- ---------------------------------------------------------------- users (staff = id equals the identity provider's 'sub'; service = internal workers)
CREATE TABLE mda.users (
  id                 uuid PRIMARY KEY,
  kind               text NOT NULL CHECK (kind IN ('staff','service')),
  email              text CHECK (email IS NULL OR (length(email) BETWEEN 3 AND 254 AND position('@' IN email) > 1)),
  display_name       text NOT NULL CHECK (btrim(display_name) <> '' AND length(display_name) <= 200),
  disabled_at        timestamptz,
  tokens_valid_after timestamptz NOT NULL DEFAULT 'epoch',      -- sessions issued before this instant are revoked
  created_at         timestamptz NOT NULL,
  created_by         uuid NOT NULL REFERENCES mda.users(id),
  updated_at         timestamptz NOT NULL,
  updated_by         uuid NOT NULL REFERENCES mda.users(id),
  CHECK (kind = 'service' OR email IS NOT NULL)
);
CREATE UNIQUE INDEX users_email_key ON mda.users (lower(email)) WHERE email IS NOT NULL;
CREATE TRIGGER users_stamp BEFORE INSERT OR UPDATE ON mda.users FOR EACH ROW EXECUTE FUNCTION mda.stamp_actor('kind');
CREATE TRIGGER users_no_delete BEFORE DELETE OR TRUNCATE ON mda.users FOR EACH STATEMENT EXECUTE FUNCTION mda.forbid_change();
ALTER TABLE mda.users ENABLE ROW LEVEL SECURITY; ALTER TABLE mda.users FORCE ROW LEVEL SECURITY;

-- ---------------------------------------------------------------- tenants (accountancy practices)
CREATE TABLE mda.tenants (
  id           uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  name         text NOT NULL CHECK (btrim(name) <> '' AND length(name) <= 200),
  slug         text NOT NULL UNIQUE CHECK (slug ~ '^[a-z0-9][a-z0-9-]{1,62}$'),
  is_synthetic boolean NOT NULL,
  created_at   timestamptz NOT NULL, created_by uuid NOT NULL REFERENCES mda.users(id),
  updated_at   timestamptz NOT NULL, updated_by uuid NOT NULL REFERENCES mda.users(id)
);
CREATE TRIGGER tenants_stamp BEFORE INSERT OR UPDATE ON mda.tenants FOR EACH ROW EXECUTE FUNCTION mda.stamp_actor('is_synthetic','slug');
CREATE TRIGGER tenants_no_delete BEFORE DELETE OR TRUNCATE ON mda.tenants FOR EACH STATEMENT EXECUTE FUNCTION mda.forbid_change();
-- Demo/staging deployments hold synthetic practices only; a production deployment holds real practices only. Never mixed.
CREATE FUNCTION mda.tenant_environment_guard() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE env text := mda.current_environment();
BEGIN
  IF env IS NULL THEN RAISE EXCEPTION 'deployment environment is not declared: refusing to create a tenant' USING ERRCODE = '42501'; END IF;
  IF env IN ('demo','staging') AND NOT NEW.is_synthetic THEN
    RAISE EXCEPTION 'a % deployment may only hold synthetic tenants', env USING ERRCODE = '42501';
  END IF;
  IF env = 'production' AND NEW.is_synthetic THEN
    RAISE EXCEPTION 'a production deployment may not hold synthetic tenants' USING ERRCODE = '42501';
  END IF;
  RETURN NEW;
END $$;
CREATE TRIGGER tenants_environment BEFORE INSERT ON mda.tenants FOR EACH ROW EXECUTE FUNCTION mda.tenant_environment_guard();
ALTER TABLE mda.tenants ENABLE ROW LEVEL SECURITY; ALTER TABLE mda.tenants FORCE ROW LEVEL SECURITY;

-- ---------------------------------------------------------------- memberships (the authorization source of truth; revoking takes effect on the next statement)
CREATE TABLE mda.memberships (
  id         uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  tenant_id  uuid NOT NULL REFERENCES mda.tenants(id),
  user_id    uuid NOT NULL REFERENCES mda.users(id),
  role       text NOT NULL CHECK (role IN ('admin','reviewer','read_only')),
  revoked_at timestamptz,
  revoked_by uuid REFERENCES mda.users(id),
  created_at timestamptz NOT NULL, created_by uuid NOT NULL REFERENCES mda.users(id),
  updated_at timestamptz NOT NULL, updated_by uuid NOT NULL REFERENCES mda.users(id),
  CHECK ((revoked_at IS NULL) = (revoked_by IS NULL))
);
CREATE UNIQUE INDEX memberships_active_key ON mda.memberships (tenant_id, user_id) WHERE revoked_at IS NULL;
CREATE INDEX memberships_user_idx ON mda.memberships (user_id);
CREATE TRIGGER memberships_stamp BEFORE INSERT OR UPDATE ON mda.memberships FOR EACH ROW EXECUTE FUNCTION mda.stamp_actor('tenant_id','user_id');
CREATE FUNCTION mda.membership_revocation() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  IF TG_OP = 'INSERT' THEN
    IF NEW.revoked_at IS NOT NULL THEN RAISE EXCEPTION 'a membership cannot be created already revoked' USING ERRCODE = '23514'; END IF;
    RETURN NEW;
  END IF;
  IF OLD.revoked_at IS NOT NULL AND (NEW.revoked_at IS DISTINCT FROM OLD.revoked_at OR NEW.role IS DISTINCT FROM OLD.role) THEN
    RAISE EXCEPTION 'a revoked membership is final; create a new membership instead' USING ERRCODE = '42501';
  END IF;
  IF NEW.revoked_at IS NOT NULL AND OLD.revoked_at IS NULL THEN NEW.revoked_at := now(); NEW.revoked_by := mda.current_actor_id(); END IF;
  RETURN NEW;
END $$;
CREATE TRIGGER memberships_revocation BEFORE INSERT OR UPDATE ON mda.memberships FOR EACH ROW EXECUTE FUNCTION mda.membership_revocation();
CREATE TRIGGER memberships_no_delete BEFORE DELETE OR TRUNCATE ON mda.memberships FOR EACH STATEMENT EXECUTE FUNCTION mda.forbid_change();
ALTER TABLE mda.memberships ENABLE ROW LEVEL SECURITY; ALTER TABLE mda.memberships FORCE ROW LEVEL SECURITY;

-- ---------------------------------------------------------------- policy lookups (SECURITY DEFINER, owned by mda_policy which may only read memberships/users)
GRANT SELECT ON mda.memberships, mda.users TO mda_policy;
CREATE POLICY memberships_policy_read ON mda.memberships FOR SELECT TO mda_policy USING (true);
CREATE POLICY users_policy_read       ON mda.users       FOR SELECT TO mda_policy USING (true);

-- The caller's effective role in a tenant, or NULL. NULL when: no actor, membership absent/revoked, user disabled, token issued before the
-- user's revocation watermark (or no token timestamp), or an admin whose session did not use MFA (privileged accounts need MFA).
CREATE FUNCTION mda.actor_role(p_tenant uuid) RETURNS text LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog, mda AS $$
  SELECT m.role FROM mda.memberships m JOIN mda.users u ON u.id = m.user_id
  WHERE m.tenant_id = p_tenant AND m.user_id = mda.current_actor_id() AND m.revoked_at IS NULL
    AND u.kind = 'staff' AND u.disabled_at IS NULL AND mda.current_token_iat() >= u.tokens_valid_after
    AND (m.role <> 'admin' OR mda.current_mfa())
$$;
CREATE FUNCTION mda.actor_is_service() RETURNS boolean LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog, mda AS $$
  SELECT EXISTS (SELECT 1 FROM mda.users u WHERE u.id = mda.current_actor_id() AND u.kind = 'service' AND u.disabled_at IS NULL)
$$;
GRANT EXECUTE ON FUNCTION mda.current_actor_id(), mda.current_tenant_id(), mda.current_mfa(), mda.current_token_iat(), mda.current_environment()
  TO mda_authenticated, mda_service, mda_policy, mda_audit;
GRANT EXECUTE ON FUNCTION mda.actor_role(uuid) TO mda_authenticated, mda_service, mda_audit;
GRANT EXECUTE ON FUNCTION mda.actor_is_service() TO mda_authenticated, mda_service, mda_audit;
-- Grants come first: ALTER ... OWNER carries the existing grants over to the new owner, while a former owner can no longer grant.
-- ALTER ... OWNER needs CREATE on the schema for the new owner; it is granted for these two statements only and withdrawn at once.
GRANT CREATE ON SCHEMA mda TO mda_policy;
ALTER FUNCTION mda.actor_role(uuid) OWNER TO mda_policy;
ALTER FUNCTION mda.actor_is_service() OWNER TO mda_policy;
REVOKE CREATE ON SCHEMA mda FROM mda_policy;

-- ---------------------------------------------------------------- policies: signed-in staff
CREATE POLICY tenants_staff_read ON mda.tenants FOR SELECT TO mda_authenticated USING (mda.actor_role(id) IS NOT NULL);
CREATE POLICY memberships_staff_read ON mda.memberships FOR SELECT TO mda_authenticated
  USING (user_id = mda.current_actor_id() OR (tenant_id = mda.current_tenant_id() AND mda.actor_role(tenant_id) = 'admin'));
CREATE POLICY memberships_admin_revoke ON mda.memberships FOR UPDATE TO mda_authenticated
  USING (tenant_id = mda.current_tenant_id() AND mda.actor_role(tenant_id) = 'admin')
  WITH CHECK (tenant_id = mda.current_tenant_id() AND mda.actor_role(tenant_id) = 'admin');
CREATE POLICY users_staff_read ON mda.users FOR SELECT TO mda_authenticated
  USING (id = mda.current_actor_id()
         OR (mda.actor_role(mda.current_tenant_id()) = 'admin'
             AND EXISTS (SELECT 1 FROM mda.memberships m WHERE m.user_id = users.id AND m.tenant_id = mda.current_tenant_id())));

-- ---------------------------------------------------------------- policies: internal service (must act as a registered, enabled service user, inside one tenant)
CREATE POLICY tenants_service_read   ON mda.tenants FOR SELECT TO mda_service USING (mda.actor_is_service() AND id = mda.current_tenant_id());
CREATE POLICY tenants_service_insert ON mda.tenants FOR INSERT TO mda_service WITH CHECK (mda.actor_is_service());
CREATE POLICY memberships_service_read ON mda.memberships FOR SELECT TO mda_service USING (mda.actor_is_service() AND tenant_id = mda.current_tenant_id());
CREATE POLICY memberships_service_insert ON mda.memberships FOR INSERT TO mda_service WITH CHECK (mda.actor_is_service() AND tenant_id = mda.current_tenant_id());
CREATE POLICY memberships_service_update ON mda.memberships FOR UPDATE TO mda_service
  USING (mda.actor_is_service() AND tenant_id = mda.current_tenant_id()) WITH CHECK (mda.actor_is_service() AND tenant_id = mda.current_tenant_id());
CREATE POLICY users_service_read   ON mda.users FOR SELECT TO mda_service USING (mda.actor_is_service());
CREATE POLICY users_service_insert ON mda.users FOR INSERT TO mda_service WITH CHECK (mda.actor_is_service());
CREATE POLICY users_service_update ON mda.users FOR UPDATE TO mda_service USING (mda.actor_is_service()) WITH CHECK (mda.actor_is_service());
-- The migration owner may create exactly one row: the system principal that signs bootstrap writes (it needs no other table access).
CREATE POLICY users_owner_bootstrap ON mda.users FOR INSERT TO mda_owner
  WITH CHECK (id = '00000000-0000-4000-8000-000000000001' AND kind = 'service');

-- ---------------------------------------------------------------- grants (least privilege; no DELETE or TRUNCATE for anyone)
GRANT SELECT ON mda.deployment TO mda_authenticated, mda_service, mda_audit;
GRANT SELECT ON mda.tenants, mda.memberships, mda.users TO mda_authenticated, mda_service;
GRANT UPDATE (role, revoked_at) ON mda.memberships TO mda_authenticated;
GRANT INSERT ON mda.tenants, mda.memberships, mda.users TO mda_service;
GRANT UPDATE (role, revoked_at) ON mda.memberships TO mda_service;
GRANT UPDATE (email, display_name, disabled_at, tokens_valid_after) ON mda.users TO mda_service;

-- ---------------------------------------------------------------- bootstrap: the system principal (signs seed/provisioning writes)
SELECT set_config('app.actor_id', '00000000-0000-4000-8000-000000000001', true);
INSERT INTO mda.users (id, kind, display_name, created_at, created_by, updated_at, updated_by)
VALUES ('00000000-0000-4000-8000-000000000001', 'service', 'System principal (bootstrap)', now(),
        '00000000-0000-4000-8000-000000000001', now(), '00000000-0000-4000-8000-000000000001');
