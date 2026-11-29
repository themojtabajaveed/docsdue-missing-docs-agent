DROP FUNCTION mda.link_status(bytea, bytea);
DROP FUNCTION mda.link_add_upload(bytea, bytea, uuid, text, text, bigint, text);
DROP FUNCTION mda.link_unlock(bytea, text, bytea);
DROP FUNCTION mda.link_view(bytea, bytea);
DROP FUNCTION mda.link_files_remaining(mda.upload_links);
DROP FUNCTION mda.link_session_ok(mda.upload_links, bytea);
DROP FUNCTION mda.link_resolve(bytea, bytea, boolean);
DROP FUNCTION mda.audit_preview(uuid, integer);
DROP TABLE mda.document_previews;
DROP POLICY uploads_linkdef_insert ON mda.uploads;
DROP POLICY uploads_linkdef_read ON mda.uploads;
REVOKE ALL ON mda.uploads FROM mda_linkdef;
REVOKE UPDATE (preview_status, preview_pages, preview_reason) ON mda.uploads FROM mda_service;
ALTER TABLE mda.uploads DROP CONSTRAINT uploads_preview_consistent;
ALTER TABLE mda.uploads DROP COLUMN preview_reason, DROP COLUMN preview_pages, DROP COLUMN preview_status;
ALTER TABLE mda.uploads DROP CONSTRAINT uploads_link_fk;
ALTER TABLE mda.uploads DROP COLUMN upload_link_id;
CREATE OR REPLACE FUNCTION mda.upload_transition() RETURNS trigger LANGUAGE plpgsql AS $$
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
DROP TABLE mda.link_sessions;
DROP TABLE mda.upload_links;
DROP FUNCTION mda.upload_link_guard();
DROP POLICY jobs_linkdef_read ON mda.jobs;
REVOKE ALL ON mda.jobs FROM mda_linkdef;
DROP POLICY tenants_linkdef_read ON mda.tenants;
REVOKE ALL ON mda.tenants FROM mda_linkdef;
DROP POLICY deployment_read_linkdef ON mda.deployment;
REVOKE ALL ON mda.deployment FROM mda_linkdef;
REVOKE EXECUTE ON FUNCTION mda.current_actor_id(), mda.current_tenant_id(), mda.current_environment() FROM mda_linkdef;
SET LOCAL ROLE mda_policy;
REVOKE EXECUTE ON FUNCTION mda.actor_role(uuid), mda.actor_is_service() FROM mda_linkdef;
SET LOCAL ROLE mda_owner;
REVOKE USAGE ON SCHEMA mda FROM mda_link, mda_linkdef;
DROP POLICY users_owner_bootstrap_link ON mda.users;
