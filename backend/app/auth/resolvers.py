"""Narrow resolver functions for the signed-in user's tenant memberships and portal grants.

Invokes the database SECURITY DEFINER functions inside a transaction-local
app.current_user_id context (as brades_app_user). Only active staff memberships
(is_active = TRUE) and unrevoked portal grants (is_revoked = FALSE) in ACTIVE
tenants for non-suspended users are returned.
"""
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional
import psycopg

from backend.app.db.pools import pool_manager


@dataclass(frozen=True)
class ResolvedStaffMembership:
    tenant_id: str
    tenant_legal_name: str
    tenant_trade_name: str
    jurisdiction_code: str
    branding_config: Dict[str, Any]
    membership_id: str
    staff_email: str
    full_name: str
    roles: List[str]
    team_scope: str


@dataclass(frozen=True)
class ResolvedPortalGrant:
    tenant_id: str
    tenant_legal_name: str
    tenant_trade_name: str
    jurisdiction_code: str
    branding_config: Dict[str, Any]
    grant_id: str
    party_id: str
    party_display_name: str
    party_type: str
    engagement_id: str
    engagement_name: str
    industry_module: str
    engagement_status: str
    granted_capacity: str
    scope_permissions: List[str]


@dataclass(frozen=True)
class ResolvedTenantSummary:
    tenant_id: str
    legal_name: str
    trade_name: str
    jurisdiction_code: str
    branding_config: Dict[str, Any]
    has_staff_membership: bool
    staff_membership_id: Optional[str]
    staff_roles: List[str] = field(default_factory=list)
    staff_team_scope: Optional[str] = None
    portal_grant_count: int = 0
    portal_engagement_ids: List[str] = field(default_factory=list)


@dataclass(frozen=True)
class ResolvedUserAccess:
    user_id: str
    staff_memberships: List[ResolvedStaffMembership]
    portal_grants: List[ResolvedPortalGrant]
    tenants: List[ResolvedTenantSummary]

    def is_authorized_for_tenant(self, tenant_id: str) -> bool:
        return any(m.tenant_id == tenant_id for m in self.staff_memberships) or any(
            g.tenant_id == tenant_id for g in self.portal_grants
        )

    def get_staff_membership(self, tenant_id: str) -> Optional[ResolvedStaffMembership]:
        for m in self.staff_memberships:
            if m.tenant_id == tenant_id:
                return m
        return None

    def get_portal_grants(self, tenant_id: str) -> List[ResolvedPortalGrant]:
        return [g for g in self.portal_grants if g.tenant_id == tenant_id]


def _query_staff_memberships(
    conn: psycopg.Connection,
    tenant_id: Optional[str] = None,
) -> List[ResolvedStaffMembership]:
    with conn.cursor() as cur:
        cur.execute(
            """
            SELECT tenant_id, tenant_legal_name, tenant_trade_name,
                   jurisdiction_code, branding_config, membership_id,
                   staff_email, full_name, roles, team_scope
              FROM public.resolve_user_staff_memberships(%s);
            """,
            (tenant_id,),
        )
        rows = cur.fetchall()

    return [
        ResolvedStaffMembership(
            tenant_id=r[0],
            tenant_legal_name=r[1],
            tenant_trade_name=r[2],
            jurisdiction_code=r[3],
            branding_config=r[4] or {},
            membership_id=r[5],
            staff_email=r[6],
            full_name=r[7],
            roles=list(r[8] or []),
            team_scope=r[9],
        )
        for r in rows
    ]


def _query_portal_grants(
    conn: psycopg.Connection,
    tenant_id: Optional[str] = None,
) -> List[ResolvedPortalGrant]:
    with conn.cursor() as cur:
        cur.execute(
            """
            SELECT tenant_id, tenant_legal_name, tenant_trade_name,
                   jurisdiction_code, branding_config, grant_id,
                   party_id, party_display_name, party_type,
                   engagement_id, engagement_name, industry_module,
                   engagement_status, granted_capacity, scope_permissions
              FROM public.resolve_user_portal_grants(%s);
            """,
            (tenant_id,),
        )
        rows = cur.fetchall()

    return [
        ResolvedPortalGrant(
            tenant_id=r[0],
            tenant_legal_name=r[1],
            tenant_trade_name=r[2],
            jurisdiction_code=r[3],
            branding_config=r[4] or {},
            grant_id=r[5],
            party_id=r[6],
            party_display_name=r[7],
            party_type=r[8],
            engagement_id=r[9],
            engagement_name=r[10],
            industry_module=r[11],
            engagement_status=r[12],
            granted_capacity=r[13],
            scope_permissions=list(r[14] or []),
        )
        for r in rows
    ]


def _query_tenants(conn: psycopg.Connection) -> List[ResolvedTenantSummary]:
    with conn.cursor() as cur:
        cur.execute(
            """
            SELECT tenant_id, legal_name, trade_name, jurisdiction_code,
                   branding_config, has_staff_membership, staff_membership_id,
                   staff_roles, staff_team_scope, portal_grant_count,
                   portal_engagement_ids
              FROM public.resolve_user_tenants();
            """
        )
        rows = cur.fetchall()

    return [
        ResolvedTenantSummary(
            tenant_id=r[0],
            legal_name=r[1],
            trade_name=r[2],
            jurisdiction_code=r[3],
            branding_config=r[4] or {},
            has_staff_membership=bool(r[5]),
            staff_membership_id=r[6],
            staff_roles=list(r[7] or []),
            staff_team_scope=r[8],
            portal_grant_count=int(r[9] or 0),
            portal_engagement_ids=list(r[10] or []),
        )
        for r in rows
    ]


def resolve_user_staff_memberships(
    user_id: str,
    tenant_id: Optional[str] = None,
    conn: Optional[psycopg.Connection] = None,
) -> List[ResolvedStaffMembership]:
    if conn is not None:
        return _query_staff_memberships(conn, tenant_id=tenant_id)
    with pool_manager.user_transaction(user_id) as tx_conn:
        return _query_staff_memberships(tx_conn, tenant_id=tenant_id)


def resolve_user_portal_grants(
    user_id: str,
    tenant_id: Optional[str] = None,
    conn: Optional[psycopg.Connection] = None,
) -> List[ResolvedPortalGrant]:
    if conn is not None:
        return _query_portal_grants(conn, tenant_id=tenant_id)
    with pool_manager.user_transaction(user_id) as tx_conn:
        return _query_portal_grants(tx_conn, tenant_id=tenant_id)


def resolve_user_tenants(
    user_id: str,
    conn: Optional[psycopg.Connection] = None,
) -> List[ResolvedTenantSummary]:
    if conn is not None:
        return _query_tenants(conn)
    with pool_manager.user_transaction(user_id) as tx_conn:
        return _query_tenants(tx_conn)


def resolve_user_access(
    user_id: str,
    tenant_id: Optional[str] = None,
    conn: Optional[psycopg.Connection] = None,
) -> ResolvedUserAccess:
    if conn is not None:
        memberships = _query_staff_memberships(conn, tenant_id=tenant_id)
        grants = _query_portal_grants(conn, tenant_id=tenant_id)
        tenants = _query_tenants(conn)
        if tenant_id is not None:
            tenants = [t for t in tenants if t.tenant_id == tenant_id]
        return ResolvedUserAccess(
            user_id=user_id,
            staff_memberships=memberships,
            portal_grants=grants,
            tenants=tenants,
        )

    with pool_manager.user_transaction(user_id) as tx_conn:
        memberships = _query_staff_memberships(tx_conn, tenant_id=tenant_id)
        grants = _query_portal_grants(tx_conn, tenant_id=tenant_id)
        tenants = _query_tenants(tx_conn)
        if tenant_id is not None:
            tenants = [t for t in tenants if t.tenant_id == tenant_id]
        return ResolvedUserAccess(
            user_id=user_id,
            staff_memberships=memberships,
            portal_grants=grants,
            tenants=tenants,
        )
