-- Destroys all identity data. The runner refuses this on a production deployment (recover by restoring a backup instead).
DROP SCHEMA mda CASCADE;
