-- Azure PostgreSQL bootstrap. Run only with the server/migration administrator.
-- Unlike the frozen local bootstrap, do not ALTER SUPERUSER/BYPASSRLS attributes:
-- Azure administrators cannot set them, even to false on some server versions.
-- New roles default to both false; existing roles are inspected and rejected.
DO $$
DECLARE role_name TEXT; role_row RECORD;
BEGIN
 FOREACH role_name IN ARRAY ARRAY['brades_schema_owner','brades_command_owner','brades_app_user','brades_auth_user'] LOOP
  SELECT * INTO role_row FROM pg_roles WHERE rolname=role_name;
  IF NOT FOUND THEN
   EXECUTE format('CREATE ROLE %I %s',role_name,CASE WHEN role_name IN ('brades_app_user','brades_auth_user') THEN 'LOGIN' ELSE 'NOLOGIN' END);
  ELSIF role_row.rolsuper OR role_row.rolbypassrls OR role_row.rolcreaterole OR role_row.rolcreatedb OR role_row.rolreplication THEN
   RAISE EXCEPTION 'UNSAFE_EXISTING_ROLE: %',role_name;
  END IF;
  -- Azure already grants the creator membership/administration. Granting
  -- ADMIN back to that grantor is rejected by PostgreSQL 16 (0LP01).
  IF NOT pg_has_role(current_user,role_name,'MEMBER') THEN
   EXECUTE format('GRANT %I TO %I',role_name,current_user);
  END IF;
 END LOOP;
END $$;
ALTER ROLE brades_schema_owner NOLOGIN NOCREATEDB NOCREATEROLE;
ALTER ROLE brades_command_owner NOLOGIN NOCREATEDB NOCREATEROLE;
ALTER ROLE brades_app_user LOGIN NOCREATEDB NOCREATEROLE;
ALTER ROLE brades_auth_user LOGIN NOCREATEDB NOCREATEROLE;
