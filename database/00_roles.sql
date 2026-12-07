-- ============================================================================
-- Brades.AI cluster-level roles. Idempotent; run once per cluster as a superuser.
--
--   brades_schema_owner   Owns tables. Never used by application traffic.
--   brades_command_owner  Owns guarded command functions (SECURITY DEFINER).
--                         NOLOGIN, NOSUPERUSER, NOBYPASSRLS: commands remain
--                         subject to tenant RLS.
--   brades_app_user       Runtime role used by the application server.
--   brades_auth_user      Authentication role for credentials and sessions only.
-- ============================================================================

DO $$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'brades_schema_owner') THEN
        CREATE ROLE brades_schema_owner NOLOGIN;
    END IF;
    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'brades_command_owner') THEN
        CREATE ROLE brades_command_owner NOLOGIN;
    END IF;
    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'brades_app_user') THEN
        CREATE ROLE brades_app_user LOGIN;
    END IF;
    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'brades_auth_user') THEN
        CREATE ROLE brades_auth_user LOGIN;
    END IF;
END $$;

ALTER ROLE brades_schema_owner  NOSUPERUSER NOBYPASSRLS NOCREATEROLE;
ALTER ROLE brades_command_owner NOLOGIN NOSUPERUSER NOBYPASSRLS NOCREATEDB NOCREATEROLE;
ALTER ROLE brades_app_user      LOGIN NOSUPERUSER NOBYPASSRLS NOCREATEDB NOCREATEROLE;
ALTER ROLE brades_auth_user     LOGIN NOSUPERUSER NOBYPASSRLS NOCREATEDB NOCREATEROLE;
