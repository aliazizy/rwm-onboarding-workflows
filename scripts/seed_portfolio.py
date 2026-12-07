"""Seed a fictional browser walkthrough in the dedicated portfolio cluster only."""
import os
import sys
from pathlib import Path
from urllib.parse import urlsplit

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

def main():
    bootstrap = os.environ.get("BOOTSTRAP_DATABASE_URL", "")
    parsed = urlsplit(bootstrap)
    if parsed.hostname != "127.0.0.1" or parsed.port != 58416 or parsed.username != "rwm_preview_admin":
        raise SystemExit("Use only the dedicated local portfolio cluster on port 58416, owned by rwm_preview_admin.")
    for key, role in [("DATABASE_URL", "brades_app_user"), ("AUTH_DATABASE_URL", "brades_auth_user")]:
        url = urlsplit(os.environ.get(key, ""))
        if url.hostname != parsed.hostname or url.port != parsed.port or url.username != role or url.path != "/brades_dev":
            raise SystemExit(f"{key} must address the matching restricted role in the isolated portfolio database.")

    import psycopg
    from backend.tests import test_phase3_client_invitations_and_intake as helpers
    from backend.app.db.pools import pool_manager
    from backend.app.cases.service import create_onboarding_case
    from backend.app.intake.service import save_intake_draft
    from backend.app.invitations.service import issue_client_invitation, accept_invitation

    helpers._phase3_dbname = "brades_dev"
    pool_manager.init_pools(app_dsn=os.environ["DATABASE_URL"], auth_dsn=os.environ["AUTH_DATABASE_URL"])
    try:
        tenant = helpers._create_unique_tenant("rwm_portfolio")
        adviser = helpers._create_user("adviser@rwm.example", "RwmDemo!2026-Local")
        membership = helpers._create_staff_member(tenant, adviser, "adviser@rwm.example", ["AdviserOperator", "TenantAdmin"])
        client = helpers._create_user("client@rwm.example", "RwmDemo!2026-Local")
        with psycopg.connect(helpers.get_bootstrap_dsn("brades_dev")) as conn:
            conn.execute("UPDATE tenants SET legal_name='RWM Portfolio Demonstration',trade_name='RWM',branding_config='{}'::jsonb WHERE tenant_id=%s", (tenant,))
            conn.execute("UPDATE staff_memberships SET full_name='Synthetic Demo Adviser' WHERE tenant_id=%s AND user_id=%s", (tenant, adviser))
        with pool_manager.tenant_transaction(adviser, tenant) as conn:
            case = create_onboarding_case(conn, "Jordan Lane — fictional portfolio client", "Jordan", "Lane", "client@rwm.example", assigned_operator_id=membership, adviser_id=membership)
            save_intake_draft(conn, case["case_id"], 1, [
                {"step_key":"personal_details", "field_key":"first_name", "field_value":"Jordan"},
                {"step_key":"personal_details", "field_key":"last_name", "field_value":"Lane"},
                {"step_key":"contact_info", "field_key":"primary_email", "field_value":"client@rwm.example"},
            ])
            invitation = issue_client_invitation(conn, case["case_id"], "client@rwm.example")
        with pool_manager.tenant_transaction(client, tenant) as conn:
            accept_invitation(conn, invitation["invitation_id"])
        print("Fictional portfolio accounts ready: adviser@rwm.example and client@rwm.example")
        print("Shared local demo password: RwmDemo!2026-Local")
    finally:
        pool_manager.close_pools()

if __name__ == "__main__":
    main()
