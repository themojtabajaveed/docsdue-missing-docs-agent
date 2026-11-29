-- Public demo site (M10): the only data the public site stores. Apply once to the site's own Postgres (Supabase or any PostgreSQL 13+),
-- as the database owner: psql "$DATABASE_URL" -f db/public/0001_pilot_requests.sql   (idempotent). See docs/DEPLOY_DEMO.md.
-- The table lives in schema docsdue, NOT in Supabase's API-exposed "public" schema; row-level security is on with no policy, and every grant is
-- revoked from PUBLIC (and from Supabase's anon and authenticated roles when they exist). The site writes through two narrow functions only.
-- No IP address, no cookie, no tracking data is stored.
CREATE SCHEMA IF NOT EXISTS docsdue;
REVOKE ALL ON SCHEMA docsdue FROM PUBLIC;

CREATE TABLE IF NOT EXISTS docsdue.pilot_requests (
  id             uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  created_at     timestamptz NOT NULL DEFAULT now(),
  name           text NOT NULL CHECK (char_length(name) BETWEEN 1 AND 100),
  firm           text NOT NULL CHECK (char_length(firm) BETWEEN 1 AND 150),
  email          text NOT NULL CHECK (char_length(email) BETWEEN 3 AND 254 AND email !~ '[\r\n,;<>[:space:]]'),
  message        text NOT NULL DEFAULT '' CHECK (char_length(message) <= 2000),
  notice_version text NOT NULL CHECK (char_length(notice_version) <= 20)
);
CREATE INDEX IF NOT EXISTS pilot_requests_created_idx ON docsdue.pilot_requests (created_at);
ALTER TABLE docsdue.pilot_requests ENABLE ROW LEVEL SECURITY;
REVOKE ALL ON docsdue.pilot_requests FROM PUBLIC;

-- Counts for the site-wide caps (last 24 hours, all time), and the one insert the site may make. SECURITY DEFINER with a fixed search_path,
-- so a least-privilege login (0002) can add a request and count them, but never read, change or delete one.
CREATE OR REPLACE FUNCTION docsdue.request_counts(OUT last_day bigint, OUT total bigint) LANGUAGE sql SECURITY DEFINER SET search_path = pg_catalog, docsdue AS $$
  SELECT count(*) FILTER (WHERE created_at > now() - interval '1 day'), count(*) FROM docsdue.pilot_requests
$$;
CREATE OR REPLACE FUNCTION docsdue.add_request(p_name text, p_firm text, p_email text, p_message text, p_notice text) RETURNS uuid
  LANGUAGE sql SECURITY DEFINER SET search_path = pg_catalog, docsdue AS $$
  INSERT INTO docsdue.pilot_requests (name, firm, email, message, notice_version) VALUES (p_name, p_firm, p_email, coalesce(p_message, ''), p_notice) RETURNING id
$$;
REVOKE ALL ON FUNCTION docsdue.request_counts(), docsdue.add_request(text, text, text, text, text) FROM PUBLIC;

DO $$
DECLARE r text;
BEGIN
  FOREACH r IN ARRAY ARRAY['anon', 'authenticated'] LOOP                -- Supabase's API roles: nothing in docsdue is theirs
    IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = r) THEN
      EXECUTE format('REVOKE ALL ON SCHEMA docsdue FROM %I', r);
      EXECUTE format('REVOKE ALL ON ALL TABLES IN SCHEMA docsdue FROM %I', r);
      EXECUTE format('REVOKE ALL ON ALL FUNCTIONS IN SCHEMA docsdue FROM %I', r);
    END IF;
  END LOOP;
END $$;
