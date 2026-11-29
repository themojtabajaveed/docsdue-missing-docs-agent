-- 0010 send intents and reconciliation (M7). An approved draft becomes at most ONE send intent (one per approval: a double click is the same intent).
-- A worker dispatches it through the configured transport with the intent id as the idempotency key, after re-checking under a lock that the
-- approval is still valid; it records what the provider said. A request that may have been accepted but got no answer is 'unknown' and is
-- reconciled by asking the provider, never by sending again. Provider events (signed webhooks) are appended once each and only move a status
-- forward. The only transport that exists in code is the loopback test fake: nothing here can send a real message.

-- ---------------------------------------------------------------- the dispatcher's identity
CREATE POLICY users_owner_bootstrap_dispatch ON mda.users FOR INSERT TO mda_owner
  WITH CHECK (id = '00000000-0000-4000-8000-000000000005' AND kind = 'service');
SELECT set_config('app.actor_id', '00000000-0000-4000-8000-000000000001', true);
DO $$ BEGIN
  INSERT INTO mda.users (id, kind, display_name) VALUES ('00000000-0000-4000-8000-000000000005', 'service', 'Send dispatcher');
EXCEPTION WHEN unique_violation THEN NULL;
END $$;

CREATE TABLE mda.send_allowlist (
  id         uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  tenant_id  uuid NOT NULL REFERENCES mda.tenants(id),
  address    text NOT NULL CHECK (address = lower(address) AND length(address) <= 254 AND position('@' IN address) > 1 AND address !~ '[[:cntrl:][:space:]]'),
  reason     text NOT NULL CHECK (length(btrim(reason)) BETWEEN 3 AND 500 AND reason !~ '[\x00-\x08\x0b\x0c\x0e-\x1f]'),
  revoked_at timestamptz,
  created_at timestamptz NOT NULL, created_by uuid NOT NULL REFERENCES mda.users(id),
  updated_at timestamptz NOT NULL, updated_by uuid NOT NULL REFERENCES mda.users(id),
  UNIQUE (tenant_id, id)
);
CREATE UNIQUE INDEX send_allowlist_active_key ON mda.send_allowlist (tenant_id, address) WHERE revoked_at IS NULL;
CREATE FUNCTION mda.send_allowlist_guard() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  IF TG_OP = 'INSERT' AND NEW.revoked_at IS NOT NULL THEN RAISE EXCEPTION 'an entry is created active' USING ERRCODE = '42501'; END IF;
  IF TG_OP = 'UPDATE' AND (OLD.revoked_at IS NOT NULL OR NEW.revoked_at IS NULL OR NEW.address IS DISTINCT FROM OLD.address) THEN
    RAISE EXCEPTION 'an allowlist entry can only be revoked, once' USING ERRCODE = '42501';
  END IF;
  RETURN NEW;
END $$;
CREATE TRIGGER send_allowlist_0_guard BEFORE INSERT OR UPDATE ON mda.send_allowlist FOR EACH ROW EXECUTE FUNCTION mda.send_allowlist_guard();
CREATE TRIGGER send_allowlist_stamp BEFORE INSERT OR UPDATE ON mda.send_allowlist FOR EACH ROW EXECUTE FUNCTION mda.stamp_actor('tenant_id','address','reason');
CREATE TRIGGER send_allowlist_no_delete BEFORE DELETE OR TRUNCATE ON mda.send_allowlist FOR EACH STATEMENT EXECUTE FUNCTION mda.forbid_change();
CREATE TRIGGER send_allowlist_audit AFTER INSERT OR UPDATE ON mda.send_allowlist FOR EACH ROW EXECUTE FUNCTION mda.audit_row();
ALTER TABLE mda.send_allowlist ENABLE ROW LEVEL SECURITY; ALTER TABLE mda.send_allowlist FORCE ROW LEVEL SECURITY;
CREATE POLICY send_allowlist_staff_read ON mda.send_allowlist FOR SELECT TO mda_authenticated USING (tenant_id = mda.current_tenant_id() AND mda.actor_role(tenant_id) IS NOT NULL);
CREATE POLICY send_allowlist_admin_insert ON mda.send_allowlist FOR INSERT TO mda_authenticated WITH CHECK (tenant_id = mda.current_tenant_id() AND mda.actor_role(tenant_id) = 'admin');
CREATE POLICY send_allowlist_admin_update ON mda.send_allowlist FOR UPDATE TO mda_authenticated
  USING (tenant_id = mda.current_tenant_id() AND mda.actor_role(tenant_id) = 'admin') WITH CHECK (tenant_id = mda.current_tenant_id() AND mda.actor_role(tenant_id) = 'admin');
CREATE POLICY send_allowlist_service_read ON mda.send_allowlist FOR SELECT TO mda_service USING (tenant_id = mda.current_tenant_id() AND mda.actor_is_service());
GRANT SELECT ON mda.send_allowlist TO mda_authenticated, mda_service;
GRANT INSERT (tenant_id, address, reason) ON mda.send_allowlist TO mda_authenticated;
GRANT UPDATE (revoked_at) ON mda.send_allowlist TO mda_authenticated;

CREATE TABLE mda.send_intents (
  id                  uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  tenant_id           uuid NOT NULL REFERENCES mda.tenants(id),
  job_id              uuid NOT NULL,
  draft_id            uuid NOT NULL,
  decision_id         uuid NOT NULL,
  recipient           text NOT NULL,
  message_sha256      text NOT NULL CHECK (message_sha256 ~ '^[0-9a-f]{64}$'),
  transport           text NOT NULL CHECK (transport IN ('fake')),
  state               text NOT NULL DEFAULT 'queued' CHECK (state IN ('queued','dispatching','accepted','delivered','bounced','failed','unknown','cancelled')),
  reason              text CHECK (reason IS NULL OR reason ~ '^[a-z0-9_:]{3,80}$'),
  provider_message_id text CHECK (provider_message_id IS NULL OR (length(provider_message_id) BETWEEN 1 AND 200 AND provider_message_id !~ '[[:cntrl:][:space:]]')),
  attempts            integer NOT NULL DEFAULT 0 CHECK (attempts BETWEEN 0 AND 20),
  run_after           timestamptz NOT NULL DEFAULT now(),
  lease_owner         text CHECK (lease_owner IS NULL OR length(lease_owner) <= 100),
  lease_until         timestamptz,
  version             integer NOT NULL DEFAULT 1 CHECK (version >= 1),
  created_at timestamptz NOT NULL, created_by uuid NOT NULL REFERENCES mda.users(id),
  updated_at timestamptz NOT NULL, updated_by uuid NOT NULL REFERENCES mda.users(id),
  UNIQUE (tenant_id, id),
  UNIQUE (tenant_id, decision_id),                                     -- one intent per approval: the idempotency of 'send'
  UNIQUE (provider_message_id),
  FOREIGN KEY (tenant_id, job_id) REFERENCES mda.jobs (tenant_id, id),
  FOREIGN KEY (tenant_id, draft_id) REFERENCES mda.chase_drafts (tenant_id, id),
  FOREIGN KEY (tenant_id, decision_id) REFERENCES mda.draft_decisions (tenant_id, id),
  CHECK ((state = 'dispatching') = (lease_owner IS NOT NULL AND lease_until IS NOT NULL)),
  CHECK (state NOT IN ('accepted','delivered','bounced') OR provider_message_id IS NOT NULL),
  CHECK (state NOT IN ('failed','cancelled','unknown') OR reason IS NOT NULL)
);
CREATE INDEX send_intents_due_idx ON mda.send_intents (run_after) WHERE state IN ('queued','dispatching','unknown');
CREATE FUNCTION mda.send_intent_guard() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE k record;
BEGIN
  IF TG_OP = 'INSERT' THEN
    IF NEW.state <> 'queued' OR NEW.version <> 1 OR NEW.provider_message_id IS NOT NULL OR NEW.attempts <> 0 THEN RAISE EXCEPTION 'an intent is created queued' USING ERRCODE = '42501'; END IF;
    SELECT x.action, x.draft_id, x.job_id, x.message_sha256, x.recipient INTO k FROM mda.draft_decisions x WHERE x.tenant_id = NEW.tenant_id AND x.id = NEW.decision_id;
    IF k.action IS DISTINCT FROM 'approve' OR k.draft_id IS DISTINCT FROM NEW.draft_id OR k.job_id IS DISTINCT FROM NEW.job_id
       OR k.message_sha256 IS DISTINCT FROM NEW.message_sha256 OR k.recipient IS DISTINCT FROM NEW.recipient THEN
      RAISE EXCEPTION 'an intent sends exactly an approved message to its approved recipient' USING ERRCODE = '42501';
    END IF;
    RETURN NEW;
  END IF;
  IF NEW.version <> OLD.version + 1 THEN RAISE EXCEPTION 'intent version must move by one' USING ERRCODE = '40001'; END IF;
  IF NEW.message_sha256 IS DISTINCT FROM OLD.message_sha256 OR NEW.recipient IS DISTINCT FROM OLD.recipient OR NEW.decision_id IS DISTINCT FROM OLD.decision_id
     OR NEW.draft_id IS DISTINCT FROM OLD.draft_id OR NEW.transport IS DISTINCT FROM OLD.transport THEN
    RAISE EXCEPTION 'what an intent sends, and to whom, never changes' USING ERRCODE = '42501';
  END IF;
  IF OLD.provider_message_id IS NOT NULL AND NEW.provider_message_id IS DISTINCT FROM OLD.provider_message_id THEN
    RAISE EXCEPTION 'a recorded provider message id is final' USING ERRCODE = '42501';
  END IF;
  IF NOT ((OLD.state = 'queued' AND NEW.state IN ('dispatching','cancelled'))
       OR (OLD.state = 'dispatching' AND NEW.state IN ('queued','accepted','failed','unknown','cancelled','dispatching'))
       OR (OLD.state = 'unknown' AND NEW.state IN ('accepted','queued','failed'))
       OR (OLD.state = 'accepted' AND NEW.state IN ('delivered','bounced','failed'))
       OR (OLD.state = 'delivered' AND NEW.state = 'bounced')) THEN
    RAISE EXCEPTION 'send intent transition % -> % is not allowed', OLD.state, NEW.state USING ERRCODE = '42501';
  END IF;
  IF OLD.state = 'unknown' AND NEW.state = 'queued' AND NEW.provider_message_id IS NOT NULL THEN
    RAISE EXCEPTION 'an accepted message is never queued again' USING ERRCODE = '42501';
  END IF;
  RETURN NEW;
END $$;
CREATE TRIGGER send_intents_0_guard BEFORE INSERT OR UPDATE ON mda.send_intents FOR EACH ROW EXECUTE FUNCTION mda.send_intent_guard();
CREATE TRIGGER send_intents_stamp BEFORE INSERT OR UPDATE ON mda.send_intents FOR EACH ROW EXECUTE FUNCTION mda.stamp_actor('tenant_id','job_id');
CREATE TRIGGER send_intents_no_delete BEFORE DELETE OR TRUNCATE ON mda.send_intents FOR EACH STATEMENT EXECUTE FUNCTION mda.forbid_change();
CREATE TRIGGER send_intents_audit AFTER INSERT OR UPDATE ON mda.send_intents FOR EACH ROW EXECUTE FUNCTION mda.audit_row();
ALTER TABLE mda.send_intents ENABLE ROW LEVEL SECURITY; ALTER TABLE mda.send_intents FORCE ROW LEVEL SECURITY;
CREATE POLICY send_intents_staff_read ON mda.send_intents FOR SELECT TO mda_authenticated USING (tenant_id = mda.current_tenant_id() AND mda.actor_role(tenant_id) IS NOT NULL);
CREATE POLICY send_intents_staff_insert ON mda.send_intents FOR INSERT TO mda_authenticated WITH CHECK (tenant_id = mda.current_tenant_id() AND mda.actor_role(tenant_id) IN ('admin','reviewer'));
CREATE POLICY send_intents_service_read ON mda.send_intents FOR SELECT TO mda_service USING (tenant_id = mda.current_tenant_id() AND mda.actor_is_service());
CREATE POLICY send_intents_service_update ON mda.send_intents FOR UPDATE TO mda_service
  USING (tenant_id = mda.current_tenant_id() AND mda.actor_is_service()) WITH CHECK (tenant_id = mda.current_tenant_id() AND mda.actor_is_service());
GRANT SELECT ON mda.send_intents TO mda_authenticated, mda_service;
GRANT INSERT (tenant_id, job_id, draft_id, decision_id, recipient, message_sha256, transport) ON mda.send_intents TO mda_authenticated;
GRANT UPDATE (state, reason, provider_message_id, attempts, run_after, lease_owner, lease_until, version) ON mda.send_intents TO mda_service;

CREATE TABLE mda.send_events (
  id                uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  tenant_id         uuid NOT NULL REFERENCES mda.tenants(id),
  intent_id         uuid NOT NULL,
  provider_event_id text NOT NULL UNIQUE CHECK (length(provider_event_id) BETWEEN 1 AND 200 AND provider_event_id !~ '[[:cntrl:][:space:]]'),
  event_type        text NOT NULL CHECK (event_type IN ('delivered','bounced','failed')),
  occurred_at       timestamptz NOT NULL,
  payload_sha256    text NOT NULL CHECK (payload_sha256 ~ '^[0-9a-f]{64}$'),
  applied           boolean NOT NULL,                                 -- false when it arrived out of order and could not move the status forward
  received_at       timestamptz NOT NULL DEFAULT now(),
  UNIQUE (tenant_id, id),
  FOREIGN KEY (tenant_id, intent_id) REFERENCES mda.send_intents (tenant_id, id)
);
CREATE TRIGGER send_events_immutable BEFORE UPDATE OR DELETE OR TRUNCATE ON mda.send_events FOR EACH STATEMENT EXECUTE FUNCTION mda.forbid_change();
ALTER TABLE mda.send_events ENABLE ROW LEVEL SECURITY; ALTER TABLE mda.send_events FORCE ROW LEVEL SECURITY;
CREATE POLICY send_events_staff_read ON mda.send_events FOR SELECT TO mda_authenticated USING (tenant_id = mda.current_tenant_id() AND mda.actor_role(tenant_id) IS NOT NULL);
CREATE POLICY send_events_service_read ON mda.send_events FOR SELECT TO mda_service USING (tenant_id = mda.current_tenant_id() AND mda.actor_is_service());
GRANT SELECT ON mda.send_events TO mda_authenticated, mda_service;


-- the dispatcher re-checks an approval with the job's checklist row LOCKED (the same lock every practitioner write takes), so nothing can change the
-- approval's validity mid-check. A row lock needs UPDATE privilege; WITH CHECK (false) means the service can lock the row but never change it.
GRANT UPDATE (version) ON mda.job_checklists TO mda_service;
CREATE POLICY job_checklists_service_lock ON mda.job_checklists FOR UPDATE TO mda_service
  USING (tenant_id = mda.current_tenant_id() AND mda.actor_is_service()) WITH CHECK (false);

-- ---------------------------------------------------------------- the dispatcher's claim (across practices) and the webhook's event recorder, owned by mda_queue
GRANT SELECT, UPDATE ON mda.send_intents TO mda_queue;
GRANT SELECT, INSERT ON mda.send_events TO mda_queue;
CREATE POLICY send_intents_queue_all ON mda.send_intents FOR ALL TO mda_queue USING (true) WITH CHECK (true);
CREATE POLICY send_events_queue_all ON mda.send_events FOR ALL TO mda_queue USING (true) WITH CHECK (true);

CREATE FUNCTION mda.claim_send_intent(p_worker text, p_lease_seconds integer)
RETURNS TABLE (intent_id uuid, tenant_id uuid, state text, attempts integer)
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, mda AS $$
#variable_conflict use_column
DECLARE s mda.send_intents;
BEGIN
  IF NOT mda.actor_is_service() THEN RAISE EXCEPTION 'only the internal service may claim send intents' USING ERRCODE = '42501'; END IF;
  IF p_lease_seconds IS NULL OR p_lease_seconds NOT BETWEEN 1 AND 600 THEN RAISE EXCEPTION 'lease must be 1..600 seconds' USING ERRCODE = '22023'; END IF;
  SELECT * INTO s FROM mda.send_intents q
   WHERE (q.state IN ('queued','unknown') AND q.run_after <= clock_timestamp()) OR (q.state = 'dispatching' AND q.lease_until < clock_timestamp())
   ORDER BY q.run_after, q.id LIMIT 1 FOR UPDATE SKIP LOCKED;
  IF NOT FOUND THEN RETURN; END IF;
  RETURN QUERY SELECT s.id, s.tenant_id, s.state, s.attempts;
END $$;

-- A provider event, already authenticated by the API (HMAC signature). Appended once (dedupe by the provider's event id); it moves the intent's
-- status forward only (accepted -> delivered or bounced; delivered -> bounced); an event that cannot is kept with applied = false.
CREATE FUNCTION mda.record_send_event(p_provider_message_id text, p_event_id text, p_type text, p_occurred_at timestamptz, p_payload_sha256 text)
RETURNS text LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, mda AS $$
DECLARE s mda.send_intents; nxt text; ok boolean;
BEGIN
  IF current_setting('app.webhook_verified', true) IS DISTINCT FROM 'yes' THEN RAISE EXCEPTION 'provider events are recorded only after their signature is checked' USING ERRCODE = '42501'; END IF;
  IF EXISTS (SELECT 1 FROM mda.send_events e WHERE e.provider_event_id = p_event_id) THEN RETURN 'duplicate'; END IF;
  SELECT * INTO s FROM mda.send_intents q WHERE q.provider_message_id = p_provider_message_id FOR UPDATE;
  IF NOT FOUND THEN RETURN 'unknown_message'; END IF;
  nxt := CASE p_type WHEN 'delivered' THEN 'delivered' WHEN 'bounced' THEN 'bounced' WHEN 'failed' THEN 'failed' END;
  ok := (s.state = 'accepted' AND nxt IN ('delivered','bounced','failed')) OR (s.state = 'delivered' AND nxt = 'bounced');
  INSERT INTO mda.send_events (tenant_id, intent_id, provider_event_id, event_type, occurred_at, payload_sha256, applied)
  VALUES (s.tenant_id, s.id, p_event_id, p_type, p_occurred_at, p_payload_sha256, ok);
  IF ok THEN
    PERFORM set_config('app.actor_id', '00000000-0000-4000-8000-000000000001', true);
    UPDATE mda.send_intents SET state = nxt, reason = CASE WHEN nxt IN ('failed') THEN 'provider_reported_failure' ELSE reason END, version = s.version + 1 WHERE id = s.id;
  END IF;
  RETURN CASE WHEN ok THEN 'applied' ELSE 'out_of_order' END;
END $$;
GRANT EXECUTE ON FUNCTION mda.claim_send_intent(text, integer) TO mda_service;
GRANT EXECUTE ON FUNCTION mda.record_send_event(text, text, text, timestamptz, text) TO mda_link;      -- the role for external requests verified by other means (a link token, here a signature)
GRANT EXECUTE ON FUNCTION mda.send_intent_guard(), mda.send_allowlist_guard() TO mda_authenticated, mda_service, mda_queue;
GRANT CREATE ON SCHEMA mda TO mda_queue;
ALTER FUNCTION mda.claim_send_intent(text, integer) OWNER TO mda_queue;
ALTER FUNCTION mda.record_send_event(text, text, text, timestamptz, text) OWNER TO mda_queue;
REVOKE CREATE ON SCHEMA mda FROM mda_queue;
