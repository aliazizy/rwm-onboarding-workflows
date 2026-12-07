"""Canonicalize unordered roles without hiding security-sensitive SQL drift."""
import pytest

from backend.scripts.schema_baseline import normalize_dump


@pytest.mark.parametrize("statement", [
    "CREATE POLICY tenant_isolation ON public.tenants TO {roles} USING (tenant_id = app_ctx_tenant()) WITH CHECK (tenant_id = app_ctx_tenant());",
    "GRANT SELECT, UPDATE (trade_name) ON TABLE public.tenants TO {roles} WITH GRANT OPTION;",
    "REVOKE SELECT ON TABLE public.tenants FROM {roles} CASCADE;",
])
def test_unordered_role_lists(statement):
    left = statement.format(roles='brades_command_owner, "Role, With Spaces", brades_app_user')
    right = statement.format(roles='brades_app_user, brades_command_owner, "Role, With Spaces"')
    assert normalize_dump(left) == normalize_dump(right)
    assert normalize_dump(normalize_dump(left)) == normalize_dump(left)


@pytest.mark.parametrize("original,changed", [
    ("USING (tenant_id = app_ctx_tenant())", "USING (tenant_id = app_ctx_tenant() OR TRUE)"),
    ("WITH CHECK (tenant_id = app_ctx_tenant())", "WITH CHECK (TRUE)"),
    ("TO a, b", "TO a, c"),
])
def test_policy_drift_remains_visible(original, changed):
    policy = "CREATE POLICY p ON t TO a, b USING (tenant_id = app_ctx_tenant()) WITH CHECK (tenant_id = app_ctx_tenant());"
    assert normalize_dump(policy) != normalize_dump(policy.replace(original, changed))


@pytest.mark.parametrize("original,changed", [
    ("SELECT", "UPDATE"),
    ("UPDATE (trade_name)", "UPDATE (legal_name)"),
    ("WITH GRANT OPTION", ""),
    ("TO a, b", "TO a, c"),
])
def test_permission_drift_remains_visible(original, changed):
    acl = "GRANT SELECT, UPDATE (trade_name) ON TABLE public.tenants TO a, b WITH GRANT OPTION;"
    assert normalize_dump(acl) != normalize_dump(acl.replace(original, changed))


def test_function_bodies_and_policy_literals_remain_exact():
    sql = r'''CREATE FUNCTION public.f() RETURNS text LANGUAGE plpgsql AS $body$
BEGIN
    -- CREATE POLICY hidden ON t TO z, a USING (TRUE);
    RETURN 'GRANT SELECT ON t TO z, a;';
END;
\restrict preserved_inside_function
$body$;
CREATE POLICY p ON t TO z, a USING (label = 'CREATE POLICY p ON t TO z, a;');
'''
    expected = sql.replace("ON t TO z, a USING (label", "ON t TO a, z USING (label")
    assert normalize_dump(sql) == expected
    assert normalize_dump(sql) != normalize_dump(sql.replace("RETURN", "RAISE NOTICE"))
    assert normalize_dump(sql) != normalize_dump(sql.replace("label =", "label <>"))


def test_only_top_level_dump_nonces_are_removed():
    assert normalize_dump("\\restrict abc\nSELECT 1;\n\\unrestrict abc\n") == "SELECT 1;\n"
