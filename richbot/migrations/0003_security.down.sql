DROP INDEX audit_event_at;
ALTER TABLE models DROP COLUMN params_hash;
ALTER TABLE sessions DROP COLUMN last_seen;
ALTER TABLE users DROP COLUMN mfa_last_step;
ALTER TABLE users DROP COLUMN mfa_pending;
ALTER TABLE users DROP COLUMN mfa_secret;
