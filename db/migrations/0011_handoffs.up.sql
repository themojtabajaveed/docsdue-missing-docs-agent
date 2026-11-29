-- 0011 hand-off of an approved chase to the accountant's own mailbox (M8), optional four-eyes approval (R44) and "not delivered" (R47).
-- Nothing here sends a message. A hand-off records that a still-valid approval was handed to a person as a Gmail compose link, a mailto: link or
-- plain text; the person sends it from their own mailbox, and says so (or not) in a staff send report. One approval is either handed off or sent by
-- the system, never both. Four-eyes is an optional per-practice setting (off by default): when on, nobody approves a draft version they wrote.

-- ---------------------------------------------------------------- the practice's approval policy (R44): a single approver unless an admin turns four-eyes on
CREATE TABLE mda.tenant_approval_policy (
  tenant_id       uuid PRIMARY KEY REFERENCES mda.tenants(id),
  four_eyes       boolean NOT NULL DEFAULT false,
  reason          text NOT NULL CHECK (length(btrim(reason)) BETWEEN 3 AND 500 AND reason !~ '[\x00-\x08\x0b\x0c\x0e-\x1f]'),
  version         integer NOT NULL DEFAULT 1 CHECK (version >= 1),
  last_enabled_at timestamptz,                                         -- set by the database whenever four-eyes is switched on; approvals by their author made before it are stale for good
  created_at timestamptz NOT NULL, created_by uuid NOT NULL REFERENCES mda.users(id),
  updated_at timestamptz NOT NULL, updated_by uuid NOT NULL REFERENCES mda.users(id),
  CHECK (NOT four_eyes OR last_enabled_at IS NOT NULL)
);
CREATE FUNCTION mda.approval_policy_guard() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  IF TG_OP = 'INSERT' THEN
    IF NEW.version <> 1 THEN RAISE EXCEPTION 'a policy starts at version 1' USING ERRCODE = '42501'; END IF;
    NEW.last_enabled_at := CASE WHEN NEW.four_eyes THEN clock_timestamp() END;
  ELSE
    IF NEW.version <> OLD.version + 1 THEN RAISE EXCEPTION 'policy version must move by one' USING ERRCODE = '40001'; END IF;
    NEW.last_enabled_at := CASE WHEN NEW.four_eyes AND NOT OLD.four_eyes THEN clock_timestamp() ELSE OLD.last_enabled_at END;
  END IF;
  RETURN NEW;
END $$;
CREATE TRIGGER tenant_approval_policy_0_guard BEFORE INSERT OR UPDATE ON mda.tenant_approval_policy FOR EACH ROW EXECUTE FUNCTION mda.approval_policy_guard();
CREATE TRIGGER tenant_approval_policy_stamp BEFORE INSERT OR UPDATE ON mda.tenant_approval_policy FOR EACH ROW EXECUTE FUNCTION mda.stamp_actor('tenant_id');
CREATE TRIGGER tenant_approval_policy_no_delete BEFORE DELETE OR TRUNCATE ON mda.tenant_approval_policy FOR EACH STATEMENT EXECUTE FUNCTION mda.forbid_change();
CREATE TRIGGER tenant_approval_policy_audit AFTER INSERT OR UPDATE ON mda.tenant_approval_policy FOR EACH ROW EXECUTE FUNCTION mda.audit_row();
ALTER TABLE mda.tenant_approval_policy ENABLE ROW LEVEL SECURITY; ALTER TABLE mda.tenant_approval_policy FORCE ROW LEVEL SECURITY;
CREATE POLICY tenant_approval_policy_staff_read ON mda.tenant_approval_policy FOR SELECT TO mda_authenticated USING (tenant_id = mda.current_tenant_id() AND mda.actor_role(tenant_id) IS NOT NULL);
CREATE POLICY tenant_approval_policy_admin_insert ON mda.tenant_approval_policy FOR INSERT TO mda_authenticated WITH CHECK (tenant_id = mda.current_tenant_id() AND mda.actor_role(tenant_id) = 'admin');
CREATE POLICY tenant_approval_policy_admin_update ON mda.tenant_approval_policy FOR UPDATE TO mda_authenticated
  USING (tenant_id = mda.current_tenant_id() AND mda.actor_role(tenant_id) = 'admin') WITH CHECK (tenant_id = mda.current_tenant_id() AND mda.actor_role(tenant_id) = 'admin');
CREATE POLICY tenant_approval_policy_service_read ON mda.tenant_approval_policy FOR SELECT TO mda_service USING (tenant_id = mda.current_tenant_id() AND mda.actor_is_service());
GRANT SELECT ON mda.tenant_approval_policy TO mda_authenticated, mda_service;
GRANT INSERT (tenant_id, four_eyes, reason) ON mda.tenant_approval_policy TO mda_authenticated;
GRANT UPDATE (four_eyes, reason, version) ON mda.tenant_approval_policy TO mda_authenticated;

-- Four-eyes at the database: runs after the actor stamp (trigger names sort after '_stamp'), so created_by is the real approver.
CREATE FUNCTION mda.draft_decision_four_eyes() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE author uuid; on_ boolean;
BEGIN
  IF NEW.action <> 'approve' THEN RETURN NEW; END IF;
  SELECT p.four_eyes INTO on_ FROM mda.tenant_approval_policy p WHERE p.tenant_id = NEW.tenant_id;
  IF coalesce(on_, false) THEN
    SELECT d.created_by INTO author FROM mda.chase_drafts d WHERE d.tenant_id = NEW.tenant_id AND d.id = NEW.draft_id;
    IF author = NEW.created_by THEN RAISE EXCEPTION 'four-eyes approval: the author of a draft version cannot approve it' USING ERRCODE = '42501'; END IF;
  END IF;
  RETURN NEW;
END $$;
CREATE TRIGGER draft_decisions_t_four_eyes BEFORE INSERT ON mda.draft_decisions FOR EACH ROW EXECUTE FUNCTION mda.draft_decision_four_eyes();

-- ---------------------------------------------------------------- hand-offs: a still-valid approval handed to a person (the API checks validity; this checks binding)
CREATE TABLE mda.draft_handoffs (
  id             uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  tenant_id      uuid NOT NULL REFERENCES mda.tenants(id),
  job_id         uuid NOT NULL,
  draft_id       uuid NOT NULL,
  decision_id    uuid NOT NULL,
  kind           text NOT NULL CHECK (kind IN ('gmail','mailto','text')),
  message_sha256 text NOT NULL CHECK (message_sha256 ~ '^[0-9a-f]{64}$'),
  created_at timestamptz NOT NULL, created_by uuid NOT NULL REFERENCES mda.users(id),
  updated_at timestamptz NOT NULL, updated_by uuid NOT NULL REFERENCES mda.users(id),
  UNIQUE (tenant_id, id),
  FOREIGN KEY (tenant_id, job_id) REFERENCES mda.jobs (tenant_id, id),
  FOREIGN KEY (tenant_id, draft_id) REFERENCES mda.chase_drafts (tenant_id, id),
  FOREIGN KEY (tenant_id, decision_id) REFERENCES mda.draft_decisions (tenant_id, id)
);
CREATE INDEX draft_handoffs_decision_idx ON mda.draft_handoffs (tenant_id, decision_id);
CREATE INDEX draft_handoffs_job_idx ON mda.draft_handoffs (tenant_id, job_id);
CREATE FUNCTION mda.draft_handoff_guard() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE k record; d record;
BEGIN
  PERFORM pg_advisory_xact_lock(hashtextextended('mda.decision:' || NEW.decision_id::text, 0));     -- serialises with a send intent for the same approval
  SELECT x.action, x.draft_id, x.job_id, x.message_sha256, x.recipient, x.checklist_version INTO k FROM mda.draft_decisions x WHERE x.tenant_id = NEW.tenant_id AND x.id = NEW.decision_id;
  SELECT x.job_id, x.message_sha256, x.recipient, x.checklist_version INTO d FROM mda.chase_drafts x WHERE x.tenant_id = NEW.tenant_id AND x.id = NEW.draft_id;
  IF k.action IS DISTINCT FROM 'approve' OR k.draft_id IS DISTINCT FROM NEW.draft_id OR k.job_id IS DISTINCT FROM NEW.job_id OR d.job_id IS DISTINCT FROM NEW.job_id
     OR k.message_sha256 IS DISTINCT FROM NEW.message_sha256 OR d.message_sha256 IS DISTINCT FROM NEW.message_sha256
     OR k.recipient IS DISTINCT FROM d.recipient OR k.checklist_version IS DISTINCT FROM d.checklist_version THEN
    RAISE EXCEPTION 'only an approved message is handed off, exactly as approved' USING ERRCODE = '42501';
  END IF;
  IF EXISTS (SELECT 1 FROM mda.send_intents s WHERE s.tenant_id = NEW.tenant_id AND s.decision_id = NEW.decision_id) THEN
    RAISE EXCEPTION 'this approval already has a system send; handing it off too would make a second message' USING ERRCODE = '42501';
  END IF;
  RETURN NEW;
END $$;
CREATE TRIGGER draft_handoffs_0_guard BEFORE INSERT ON mda.draft_handoffs FOR EACH ROW EXECUTE FUNCTION mda.draft_handoff_guard();

-- The other direction: a system send for an approval that was handed off is refused (decision D3).
CREATE FUNCTION mda.send_intent_handoff_exclusion() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  PERFORM pg_advisory_xact_lock(hashtextextended('mda.decision:' || NEW.decision_id::text, 0));
  IF EXISTS (SELECT 1 FROM mda.draft_handoffs h WHERE h.tenant_id = NEW.tenant_id AND h.decision_id = NEW.decision_id) THEN
    RAISE EXCEPTION 'this approval was handed off for sending by a person; a system send would make a second message' USING ERRCODE = '42501';
  END IF;
  RETURN NEW;
END $$;
CREATE TRIGGER send_intents_1_handoff_exclusion BEFORE INSERT ON mda.send_intents FOR EACH ROW EXECUTE FUNCTION mda.send_intent_handoff_exclusion();

-- ---------------------------------------------------------------- staff send reports: what the accountant SAYS happened (the system cannot see it)
CREATE TABLE mda.staff_send_reports (
  id          uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  tenant_id   uuid NOT NULL REFERENCES mda.tenants(id),
  job_id      uuid NOT NULL,
  draft_id    uuid NOT NULL,
  decision_id uuid NOT NULL,
  kind        text NOT NULL CHECK (kind IN ('sent_unchanged','sent_changed','not_sent','not_delivered')),
  seq         integer NOT NULL CHECK (seq IN (1, 2)),               -- for an outcome: 1 = the report, 2 = its one correction; 'not_delivered' is always 1
  note        text CHECK (note IS NULL OR (length(btrim(note)) BETWEEN 3 AND 500 AND note !~ '[\x00-\x08\x0b\x0c\x0e-\x1f]')),
  created_at timestamptz NOT NULL, created_by uuid NOT NULL REFERENCES mda.users(id),
  updated_at timestamptz NOT NULL, updated_by uuid NOT NULL REFERENCES mda.users(id),
  UNIQUE (tenant_id, id),
  FOREIGN KEY (tenant_id, job_id) REFERENCES mda.jobs (tenant_id, id),
  FOREIGN KEY (tenant_id, draft_id) REFERENCES mda.chase_drafts (tenant_id, id),
  FOREIGN KEY (tenant_id, decision_id) REFERENCES mda.draft_decisions (tenant_id, id),
  CHECK (kind NOT IN ('sent_changed','not_delivered') OR note IS NOT NULL),
  CHECK (kind <> 'not_delivered' OR seq = 1),
  CHECK (seq = 1 OR note IS NOT NULL)                                  -- a correction says why
);
CREATE UNIQUE INDEX staff_send_reports_outcome_key ON mda.staff_send_reports (tenant_id, decision_id, seq) WHERE kind <> 'not_delivered';
CREATE UNIQUE INDEX staff_send_reports_not_delivered_key ON mda.staff_send_reports (tenant_id, decision_id) WHERE kind = 'not_delivered';
CREATE INDEX staff_send_reports_job_idx ON mda.staff_send_reports (tenant_id, job_id);
CREATE FUNCTION mda.staff_send_report_guard() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE k record; n integer;
BEGIN
  PERFORM pg_advisory_xact_lock(hashtextextended('mda.decision:' || NEW.decision_id::text, 0));
  SELECT x.draft_id, x.job_id INTO k FROM mda.draft_decisions x WHERE x.tenant_id = NEW.tenant_id AND x.id = NEW.decision_id;
  IF k.draft_id IS DISTINCT FROM NEW.draft_id OR k.job_id IS DISTINCT FROM NEW.job_id THEN RAISE EXCEPTION 'no such decision for this draft' USING ERRCODE = '22023'; END IF;
  IF NOT EXISTS (SELECT 1 FROM mda.draft_handoffs h WHERE h.tenant_id = NEW.tenant_id AND h.decision_id = NEW.decision_id) THEN
    RAISE EXCEPTION 'a send can be reported only for a chase that was handed off' USING ERRCODE = '42501';
  END IF;
  IF NEW.kind = 'not_delivered' THEN NEW.seq := 1; RETURN NEW; END IF;
  SELECT count(*) INTO n FROM mda.staff_send_reports r WHERE r.tenant_id = NEW.tenant_id AND r.decision_id = NEW.decision_id AND r.kind <> 'not_delivered';
  IF n >= 2 THEN RAISE EXCEPTION 'a send report can be corrected once' USING ERRCODE = '42501'; END IF;
  NEW.seq := n + 1;
  IF NEW.seq = 2 AND NEW.note IS NULL THEN RAISE EXCEPTION 'a correction needs a note' USING ERRCODE = '23514'; END IF;
  RETURN NEW;
END $$;
CREATE TRIGGER staff_send_reports_0_guard BEFORE INSERT ON mda.staff_send_reports FOR EACH ROW EXECUTE FUNCTION mda.staff_send_report_guard();

DO $$
DECLARE t text;
BEGIN
  FOREACH t IN ARRAY ARRAY['draft_handoffs','staff_send_reports'] LOOP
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
GRANT INSERT (tenant_id, job_id, draft_id, decision_id, kind, message_sha256) ON mda.draft_handoffs TO mda_authenticated;
GRANT INSERT (tenant_id, job_id, draft_id, decision_id, kind, note) ON mda.staff_send_reports TO mda_authenticated;
GRANT EXECUTE ON FUNCTION mda.approval_policy_guard(), mda.draft_decision_four_eyes(), mda.draft_handoff_guard(), mda.send_intent_handoff_exclusion(),
                          mda.staff_send_report_guard() TO mda_authenticated, mda_service;     -- trigger functions (see 0002)

-- ---------------------------------------------------------------- a colleague's role and name, for staff who are not admins (found while building four-eyes)
-- memberships and users rows of OTHER people are visible to admins only (0001), so a reviewer could not tell that a colleague's approval is still
-- valid, nor whose it was. These two return exactly that, and only for members of the caller's own current practice; nothing else about anyone.
CREATE FUNCTION mda.member_role(p_tenant uuid, p_user uuid) RETURNS text LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog, mda AS $$
  SELECT m.role FROM mda.memberships m JOIN mda.users u ON u.id = m.user_id
  WHERE p_tenant = mda.current_tenant_id() AND mda.actor_role(p_tenant) IS NOT NULL
    AND m.tenant_id = p_tenant AND m.user_id = p_user AND m.revoked_at IS NULL AND u.kind = 'staff' AND u.disabled_at IS NULL
$$;
CREATE FUNCTION mda.member_name(p_tenant uuid, p_user uuid) RETURNS text LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog, mda AS $$
  SELECT coalesce(u.display_name, u.email) FROM mda.users u
  WHERE p_tenant = mda.current_tenant_id() AND mda.actor_role(p_tenant) IS NOT NULL
    AND u.id = p_user AND EXISTS (SELECT 1 FROM mda.memberships m WHERE m.tenant_id = p_tenant AND m.user_id = p_user)
$$;
REVOKE EXECUTE ON FUNCTION mda.member_role(uuid, uuid), mda.member_name(uuid, uuid) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION mda.member_role(uuid, uuid), mda.member_name(uuid, uuid) TO mda_authenticated;
GRANT CREATE ON SCHEMA mda TO mda_policy;
ALTER FUNCTION mda.member_role(uuid, uuid) OWNER TO mda_policy;
ALTER FUNCTION mda.member_name(uuid, uuid) OWNER TO mda_policy;
REVOKE CREATE ON SCHEMA mda FROM mda_policy;
