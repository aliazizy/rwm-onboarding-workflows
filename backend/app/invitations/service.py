"""Client invitation lifecycle service: issuance, resolution, acceptance and revocation."""
from datetime import datetime, timedelta, timezone
import hashlib
import secrets
from typing import Any, Dict, List, Optional
import uuid

import psycopg
from psycopg.rows import dict_row

from backend.app.outbox.service import local_outbox


def _hash_token(raw_token: str) -> str:
    return hashlib.sha256(raw_token.encode("utf-8")).hexdigest()


def issue_client_invitation(
    conn: psycopg.Connection,
    case_id: str,
    recipient_email: str,
    expires_in_days: int = 7,
    base_url: str = "http://localhost:8000",
    reissue: bool = False,
) -> Dict[str, Any]:
    """Issue a duplicate-safe, expiring invitation to a client case.

    - By default (`reissue=False`), retries for the same `(case_id, recipient_email)`
      while an unexpired 'Issued' invitation exists are idempotent: they return the
      existing invitation and outbox message without revoking the delivered link or
      queuing a duplicate message.
    - When `reissue=True`, any previous 'Issued' invitation for `(case_id, recipient_email)`
      is atomically marked 'Revoked' and a fresh invitation link + outbox row are persisted.
    """
    clean_email = recipient_email.strip().lower()

    with conn.cursor() as cur:
        # Verify case exists and fetch tenant branding info
        cur.execute(
            """
            SELECT c.tenant_id, c.case_state, t.trade_name, t.legal_name
              FROM public.onboarding_cases c
              JOIN public.tenants t ON t.tenant_id = c.tenant_id
             WHERE c.case_id = %s;
            """,
            (case_id,),
        )
        case_row = cur.fetchone()
        if not case_row:
            raise ValueError(f"Case {case_id} not found")
        tenant_id, case_state, trade_name, legal_name = case_row

        # Serialize even the first issuance, when no invitation row exists yet.
        # A per-recipient advisory lock avoids reversing acceptance's row-lock order.
        lock_name = f"invitation:{tenant_id}:{case_id}:{clean_email}"
        lock_id = int.from_bytes(hashlib.sha256(lock_name.encode()).digest()[:8], "big", signed=True)
        cur.execute("SELECT pg_advisory_xact_lock(%s)", (lock_id,))

        # Transition any already-expired 'Issued' invitations to 'Expired' first
        cur.execute(
            """
            UPDATE public.case_invitations
               SET status = 'Expired'
             WHERE case_id = %s
               AND lower(btrim(recipient_email)) = %s
               AND status = 'Issued'
               AND expires_at <= NOW();
            """,
            (case_id, clean_email),
        )

        if not reissue:
            cur.execute(
                """
                SELECT invitation_id, expires_at
                  FROM public.case_invitations
                 WHERE case_id = %s
                   AND lower(btrim(recipient_email)) = %s
                   AND status = 'Issued'
                   AND expires_at > NOW()
                 ORDER BY created_at DESC
                 LIMIT 1;
                """,
                (case_id, clean_email),
            )
            existing_row = cur.fetchone()
            if existing_row:
                existing_inv_id, existing_expires_at = existing_row
                existing_msg = local_outbox.get_message_for_invitation(
                    tenant_id=tenant_id,
                    invitation_id=existing_inv_id,
                    conn=conn,
                )
                if existing_msg is not None:
                    existing_url = (
                        existing_msg.metadata.get("invite_url")
                        or f"{base_url.rstrip('/')}/invite/{existing_msg.raw_token}"
                    )
                    return {
                        "invitation_id": existing_inv_id,
                        "tenant_id": tenant_id,
                        "case_id": case_id,
                        "recipient_email": clean_email,
                        "raw_token": existing_msg.raw_token,
                        "invite_url": existing_url,
                        "expires_at": existing_expires_at.isoformat(),
                        "outbox_id": existing_msg.outbox_id,
                        "reissued": False,
                    }

        raw_token = secrets.token_urlsafe(32)
        token_hash = _hash_token(raw_token)
        invitation_id = f"inv_{uuid.uuid4().hex}"
        expires_at = datetime.now(timezone.utc) + timedelta(days=expires_in_days)

        # Explicit reissue (or recovery when no outbox row exists): revoke previous 'Issued' invitations
        cur.execute(
            """
            UPDATE public.case_invitations
               SET status = 'Revoked'
             WHERE case_id = %s
               AND lower(btrim(recipient_email)) = %s
               AND status = 'Issued';
            """,
            (case_id, clean_email),
        )

        # Insert new invitation
        cur.execute(
            """
            INSERT INTO public.case_invitations (
                tenant_id, invitation_id, case_id, recipient_email,
                token_hash, status, expires_at, created_at
            ) VALUES (
                %s, %s, %s, %s,
                %s, 'Issued', %s, NOW()
            );
            """,
            (tenant_id, invitation_id, case_id, clean_email, token_hash, expires_at),
        )

    # Persist to durable PostgreSQL outbox inside the SAME database transaction
    invite_url = f"{base_url.rstrip('/')}/invite/{raw_token}"
    outbox_msg = local_outbox.send_invitation_email(
        tenant_id=tenant_id,
        recipient_email=clean_email,
        raw_token=raw_token,
        invitation_id=invitation_id,
        case_id=case_id,
        invite_url=invite_url,
        tenant_trade_name=trade_name or legal_name,
        expires_at=expires_at,
        conn=conn,
    )

    return {
        "invitation_id": invitation_id,
        "tenant_id": tenant_id,
        "case_id": case_id,
        "recipient_email": clean_email,
        "raw_token": raw_token,
        "invite_url": invite_url,
        "expires_at": expires_at.isoformat(),
        "outbox_id": outbox_msg.outbox_id,
        "reissued": bool(reissue),
    }


def resolve_invitation_token(
    conn: psycopg.Connection,
    raw_token: str,
) -> Optional[Dict[str, Any]]:
    """Resolve invitation details and tenant branding from token before authentication."""
    token_hash = _hash_token(raw_token)
    with conn.cursor() as cur:
        cur.execute(
            """
            SELECT tenant_id, invitation_id, case_id, recipient_email,
                   status, expires_at, is_expired, tenant_trade_name,
                   tenant_legal_name, branding_config, case_state, is_intake_only
              FROM public.resolve_invitation_by_token(%s);
            """,
            (token_hash,),
        )
        row = cur.fetchone()
        if not row:
            return None

        return {
            "tenant_id": row[0],
            "invitation_id": row[1],
            "case_id": row[2],
            "recipient_email": row[3],
            "status": row[4],
            "expires_at": row[5].isoformat() if row[5] else None,
            "is_expired": bool(row[6]),
            "tenant_trade_name": row[7],
            "tenant_legal_name": row[8],
            "branding_config": row[9] or {},
            "case_state": row[10],
            "is_intake_only": bool(row[11]),
        }


def accept_invitation(
    conn: psycopg.Connection,
    invitation_id: str,
) -> Dict[str, Any]:
    """Accept in the caller's transaction; EXPIRED results must commit before reporting an error."""
    with conn.cursor() as cur:
        cur.execute(
            "SELECT public.cmd_accept_invitation(%s);",
            (invitation_id,),
        )
        row = cur.fetchone()
        if not row:
            raise RuntimeError("cmd_accept_invitation returned no result")
        return dict(row[0])


def revoke_invitation(
    conn: psycopg.Connection,
    invitation_id: str,
) -> Dict[str, Any]:
    """Execute cmd_revoke_invitation under active operator context."""
    with conn.cursor() as cur:
        cur.execute(
            "SELECT public.cmd_revoke_invitation(%s);",
            (invitation_id,),
        )
        row = cur.fetchone()
        if not row:
            raise RuntimeError("cmd_revoke_invitation returned no result")
        return dict(row[0])


def list_case_invitations(
    conn: psycopg.Connection,
    case_id: str,
) -> List[Dict[str, Any]]:
    """List all invitations issued for a case."""
    with conn.cursor() as cur:
        cur.execute(
            """
            SELECT invitation_id, recipient_email, status, expires_at, created_at
              FROM public.case_invitations
             WHERE case_id = %s
             ORDER BY created_at DESC;
            """,
            (case_id,),
        )
        rows = cur.fetchall()
        return [
            {
                "invitation_id": r[0],
                "recipient_email": r[1],
                "status": r[2],
                "expires_at": r[3].isoformat() if r[3] else None,
                "created_at": r[4].isoformat() if r[4] else None,
            }
            for r in rows
        ]
