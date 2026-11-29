-- 0002 audit: append-only, hash-chained event log. Only mda_audit can INSERT, and only through SECURITY DEFINER functions that fix the action, entity and
-- shape of every event: no runtime role can write an event of its own choosing. Nobody can UPDATE, DELETE or TRUNCATE (trigger; even the owner and a superuser).
-- Row triggers record WHICH columns changed, never their values, so client data does not get copied into the log.
-- Every event also carries `source` (database trigger, API wrapper or internal service) and is linked into a per-tenant hash chain (prev_hash, row_hash), so a
-- change made behind the triggers' back (a superuser disabling them, restored backups, direct file edits) is detected by mda.verify_audit_chain().
CREATE TABLE mda.audit_events (
  id          bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  occurred_at timestamptz NOT NULL DEFAULT now(),
  tenant_id   uuid REFERENCES mda.tenants(id),
  actor_id    uuid NOT NULL REFERENCES mda.users(id),
  action      text NOT NULL CHECK (action ~ '^[a-z_]+\.[a-z_]+$'),
  entity_type text NOT NULL CHECK (entity_type ~ '^[a-z_]+$'),
  entity_id   uuid,
  detail      jsonb NOT NULL DEFAULT '{}'::jsonb,
  source      text NOT NULL CHECK (source IN ('database','api','service')),
  chain       text NOT NULL,                                    -- the tenant id, or 'system' for events outside any tenant
  chain_seq   bigint NOT NULL CHECK (chain_seq >= 1),
  prev_hash   bytea,                                            -- row_hash of the previous event in the same chain (NULL for the first)
  row_hash    bytea NOT NULL,
  UNIQUE (chain, chain_seq)
);
-- Canonical hash of an event (sha256 over every column, unit-separated; jsonb::text is canonical and escapes control characters).
CREATE FUNCTION mda.audit_hash(e mda.audit_events) RETURNS bytea LANGUAGE sql IMMUTABLE SET search_path = pg_catalog, mda AS $$
  SELECT sha256(convert_to(concat_ws(E'\x1f', 'v1', e.chain, e.chain_seq::text, coalesce(encode(e.prev_hash, 'hex'), ''), e.id::text,
                  to_char(e.occurred_at AT TIME ZONE 'UTC', 'YYYY-MM-DD"T"HH24:MI:SS.US'), coalesce(e.tenant_id::text, ''), e.actor_id::text, e.action, e.entity_type,
                  coalesce(e.entity_id::text, ''), e.source, e.detail::text), 'UTF8'))
$$;
-- Chain trigger: runs as the only role that can insert (mda_audit). The per-chain advisory lock keeps concurrent writers in one strict order.
CREATE FUNCTION mda.audit_chain() RETURNS trigger LANGUAGE plpgsql SET search_path = pg_catalog, mda AS $$
DECLARE k text := coalesce(NEW.tenant_id::text, 'system'); last_seq bigint; last_hash bytea;
BEGIN
  PERFORM pg_advisory_xact_lock(hashtextextended('mda.audit:' || k, 0));
  SELECT e.chain_seq, e.row_hash INTO last_seq, last_hash FROM mda.audit_events e WHERE e.chain = k ORDER BY e.chain_seq DESC LIMIT 1;
  NEW.chain := k; NEW.chain_seq := coalesce(last_seq, 0) + 1; NEW.prev_hash := last_hash;
  NEW.row_hash := mda.audit_hash(NEW);
  RETURN NEW;
END $$;
CREATE TRIGGER audit_events_chain BEFORE INSERT ON mda.audit_events FOR EACH ROW EXECUTE FUNCTION mda.audit_chain();
CREATE INDEX audit_events_tenant_time_idx ON mda.audit_events (tenant_id, occurred_at);
CREATE TRIGGER audit_events_append_only BEFORE UPDATE OR DELETE OR TRUNCATE ON mda.audit_events FOR EACH STATEMENT EXECUTE FUNCTION mda.forbid_change();
ALTER TABLE mda.audit_events ENABLE ROW LEVEL SECURITY; ALTER TABLE mda.audit_events FORCE ROW LEVEL SECURITY;

GRANT SELECT, INSERT ON mda.audit_events TO mda_audit;
GRANT USAGE ON SEQUENCE mda.audit_events_id_seq TO mda_audit;
CREATE POLICY audit_writer_insert ON mda.audit_events FOR INSERT TO mda_audit WITH CHECK (true);
CREATE POLICY audit_writer_read   ON mda.audit_events FOR SELECT TO mda_audit USING (true);     -- INSERT ... RETURNING needs it
CREATE POLICY audit_staff_read ON mda.audit_events FOR SELECT TO mda_authenticated
  USING (tenant_id = mda.current_tenant_id() AND mda.actor_role(tenant_id) = 'admin');
CREATE POLICY audit_service_read ON mda.audit_events FOR SELECT TO mda_service
  USING (tenant_id = mda.current_tenant_id() AND mda.actor_is_service());
GRANT SELECT ON mda.audit_events TO mda_authenticated, mda_service;

-- Row trigger: AFTER INSERT/UPDATE on audited tables.
CREATE FUNCTION mda.audit_row() RETURNS trigger LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, mda AS $$
DECLARE n jsonb := to_jsonb(NEW); o jsonb; changed text[]; k text; tid uuid;
BEGIN
  tid := CASE WHEN TG_TABLE_NAME = 'tenants' THEN (n ->> 'id')::uuid ELSE (n ->> 'tenant_id')::uuid END;
  IF TG_OP = 'UPDATE' THEN
    o := to_jsonb(OLD); changed := ARRAY[]::text[];
    FOR k IN SELECT jsonb_object_keys(n) LOOP
      IF k NOT IN ('updated_at','updated_by') AND n -> k IS DISTINCT FROM o -> k THEN changed := changed || k; END IF;
    END LOOP;
  END IF;
  INSERT INTO mda.audit_events (tenant_id, actor_id, action, entity_type, entity_id, detail, source)
  VALUES (tid, mda.current_actor_id(), TG_TABLE_NAME || '.' || lower(TG_OP), TG_TABLE_NAME, (n ->> 'id')::uuid,
          CASE WHEN TG_OP = 'UPDATE' THEN jsonb_build_object('changed_columns', to_jsonb(changed)) ELSE '{}'::jsonb END, 'database');
  RETURN NULL;
END $$;

-- Events the API reports about what staff did. The caller never chooses the action, the entity type or the shape of the detail: each wrapper below fixes
-- them. The actor and tenant come from the session, and the caller needs standing (any active role) in that tenant. Reading is allowed for every role, so every
-- role can have its own downloads and exports recorded; nobody can write anything else.
CREATE FUNCTION mda.audit_export(p_rows integer) RETURNS bigint
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, mda AS $$
DECLARE tid uuid := mda.current_tenant_id(); id bigint;
BEGIN
  IF mda.current_actor_id() IS NULL THEN RAISE EXCEPTION 'audit event rejected: no actor' USING ERRCODE = '42501'; END IF;
  IF tid IS NULL OR mda.actor_role(tid) IS NULL THEN RAISE EXCEPTION 'audit event rejected: actor has no standing in this tenant' USING ERRCODE = '42501'; END IF;
  IF p_rows IS NULL OR p_rows NOT BETWEEN 0 AND 10000000 THEN RAISE EXCEPTION 'audit event rejected: row count out of range' USING ERRCODE = '22023'; END IF;
  INSERT INTO mda.audit_events (tenant_id, actor_id, action, entity_type, entity_id, detail, source)
  VALUES (tid, mda.current_actor_id(), 'export.csv', 'jobs', NULL, jsonb_build_object('rows', p_rows), 'api') RETURNING audit_events.id INTO id;
  RETURN id;
END $$;

-- Events the internal service role reports (background workers). Not callable by staff sessions.
CREATE FUNCTION mda.record_event(p_action text, p_entity_type text, p_entity_id uuid, p_detail jsonb DEFAULT '{}'::jsonb) RETURNS bigint
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, mda AS $$
DECLARE tid uuid := mda.current_tenant_id(); id bigint;
BEGIN
  IF mda.current_actor_id() IS NULL THEN RAISE EXCEPTION 'audit event rejected: no actor' USING ERRCODE = '42501'; END IF;
  IF NOT mda.actor_is_service() THEN RAISE EXCEPTION 'audit event rejected: only the internal service may record free-form events' USING ERRCODE = '42501'; END IF;
  IF jsonb_typeof(p_detail) <> 'object' OR length(p_detail::text) > 4000 THEN RAISE EXCEPTION 'audit detail must be a small JSON object' USING ERRCODE = '22023'; END IF;
  INSERT INTO mda.audit_events (tenant_id, actor_id, action, entity_type, entity_id, detail, source)
  VALUES (tid, mda.current_actor_id(), p_action, p_entity_type, p_entity_id, p_detail, 'service') RETURNING audit_events.id INTO id;
  RETURN id;
END $$;

-- Walk every chain (service role) or the caller's own tenant chain (tenant admin) and report the first inconsistency: a gap, a broken link, or content that no
-- longer matches its hash. `head_seq` / `head_hash` are the newest event: store them somewhere the database administrator cannot write; deleting the NEWEST events
-- leaves a valid shorter chain, which only a stored head can reveal.
CREATE FUNCTION mda.verify_audit_chain(p_chain text DEFAULT NULL)
RETURNS TABLE (chain text, n_rows bigint, ok boolean, first_bad_seq bigint, problem text, head_seq bigint, head_hash text)
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, mda AS $$
#variable_conflict use_column
DECLARE tid uuid := mda.current_tenant_id(); target text;
BEGIN
  IF mda.current_actor_id() IS NULL THEN RAISE EXCEPTION 'audit verification rejected: no actor' USING ERRCODE = '42501'; END IF;
  IF mda.actor_is_service() THEN target := p_chain;
  ELSIF tid IS NOT NULL AND mda.actor_role(tid) = 'admin' THEN
    IF p_chain IS NOT NULL AND p_chain <> tid::text THEN RAISE EXCEPTION 'audit verification rejected: another chain' USING ERRCODE = '42501'; END IF;
    target := tid::text;
  ELSE RAISE EXCEPTION 'audit verification rejected: administrators of the tenant and the internal service only' USING ERRCODE = '42501';
  END IF;
  RETURN QUERY
  WITH x AS (
    SELECT e.chain AS c, e.chain_seq AS s, e.row_hash AS h,
           CASE WHEN e.chain_seq IS DISTINCT FROM coalesce(lag(e.chain_seq) OVER w, 0) + 1 THEN 'sequence gap or duplicate before this event'
                WHEN e.prev_hash IS DISTINCT FROM lag(e.row_hash) OVER w THEN 'prev_hash does not match the previous event'
                WHEN e.row_hash IS DISTINCT FROM mda.audit_hash(e) THEN 'event content does not match its hash' END AS why
    FROM mda.audit_events e WHERE target IS NULL OR e.chain = target
    WINDOW w AS (PARTITION BY e.chain ORDER BY e.chain_seq))
  SELECT x.c, count(*)::bigint, bool_and(x.why IS NULL), min(x.s) FILTER (WHERE x.why IS NOT NULL),
         (array_agg(x.why ORDER BY x.s) FILTER (WHERE x.why IS NOT NULL))[1], max(x.s), encode((array_agg(x.h ORDER BY x.s DESC))[1], 'hex')
  FROM x GROUP BY x.c ORDER BY x.c;
END $$;

GRANT EXECUTE ON FUNCTION mda.audit_export(integer) TO mda_authenticated, mda_service;
GRANT EXECUTE ON FUNCTION mda.record_event(text, text, uuid, jsonb) TO mda_service;
GRANT EXECUTE ON FUNCTION mda.verify_audit_chain(text) TO mda_authenticated, mda_service;
GRANT EXECUTE ON FUNCTION mda.audit_row() TO mda_authenticated, mda_service;     -- trigger functions are checked at CREATE TRIGGER time only; granted so firing never depends on that detail

CREATE TRIGGER tenants_audit     AFTER INSERT OR UPDATE ON mda.tenants     FOR EACH ROW EXECUTE FUNCTION mda.audit_row();
CREATE TRIGGER memberships_audit AFTER INSERT OR UPDATE ON mda.memberships FOR EACH ROW EXECUTE FUNCTION mda.audit_row();
CREATE TRIGGER users_audit       AFTER INSERT OR UPDATE ON mda.users       FOR EACH ROW EXECUTE FUNCTION mda.audit_row();

-- Hand the definer functions to mda_audit last. Ownership transfer drops the old owner's own EXECUTE, so the new owner re-grants it: later migrations
-- must be able to CREATE TRIGGER ... EXECUTE FUNCTION mda.audit_row().
GRANT CREATE ON SCHEMA mda TO mda_audit;
ALTER FUNCTION mda.audit_row() OWNER TO mda_audit;
ALTER FUNCTION mda.audit_hash(mda.audit_events) OWNER TO mda_audit;
ALTER FUNCTION mda.audit_chain() OWNER TO mda_audit;
ALTER FUNCTION mda.audit_export(integer) OWNER TO mda_audit;
ALTER FUNCTION mda.record_event(text, text, uuid, jsonb) OWNER TO mda_audit;
ALTER FUNCTION mda.verify_audit_chain(text) OWNER TO mda_audit;
REVOKE CREATE ON SCHEMA mda FROM mda_audit;
SET LOCAL ROLE mda_audit;
GRANT EXECUTE ON FUNCTION mda.audit_row() TO mda_owner;
SET LOCAL ROLE mda_owner;
