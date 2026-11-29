-- OPTIONAL, recommended: a least-privilege login for the public site, so DATABASE_URL on the web host cannot read, change or delete requests.
-- Run as the database owner AFTER 0001. Create the login first, choosing the password yourself (it never goes in a file):
--     CREATE ROLE docsdue_app LOGIN;   \password docsdue_app
-- then: psql "$OWNER_DATABASE_URL" -f db/public/0002_app_role.sql
GRANT USAGE ON SCHEMA docsdue TO docsdue_app;
GRANT EXECUTE ON FUNCTION docsdue.request_counts(), docsdue.add_request(text, text, text, text, text) TO docsdue_app;
-- no table privilege at all: docsdue_app cannot SELECT, UPDATE or DELETE pilot_requests; reading them is the owner's job (python -m public.pilot)
