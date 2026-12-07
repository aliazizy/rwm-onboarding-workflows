"""Private local email outbox persisted transactionally in PostgreSQL."""
from contextlib import contextmanager
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
import json
from typing import Any, Dict, Generator, List, Optional
import uuid

import psycopg

from backend.app.db.pools import get_current_tenant_connection, pool_manager


@dataclass
class OutboxMessage:
    outbox_id: str
    tenant_id: str
    recipient_email: str
    subject: str
    body_text: str
    body_html: Optional[str]
    raw_token: str
    invitation_id: str
    case_id: str
    created_at: str
    metadata: Dict[str, Any]


def _row_to_outbox_message(row: Any) -> OutboxMessage:
    outbox_id, tenant_id, invitation_id, case_id, recipient_email, subject, body_text, body_html, raw_token, metadata, created_at = row
    created_iso = created_at.isoformat() if hasattr(created_at, "isoformat") else str(created_at)
    meta_dict = metadata if isinstance(metadata, dict) else (json.loads(metadata) if metadata else {})
    return OutboxMessage(
        outbox_id=outbox_id,
        tenant_id=tenant_id,
        recipient_email=recipient_email,
        subject=subject,
        body_text=body_text,
        body_html=body_html,
        raw_token=raw_token,
        invitation_id=invitation_id,
        case_id=case_id,
        created_at=created_iso,
        metadata=meta_dict,
    )


class LocalOutboxService:
    """Durable PostgreSQL-backed outbox bound to the active database transaction."""

    @contextmanager
    def _query_conn(
        self,
        conn: Optional[psycopg.Connection] = None,
        tenant_id: Optional[str] = None,
    ) -> Generator[psycopg.Connection, None, None]:
        active = conn or get_current_tenant_connection()
        if active is not None:
            yield active
            return
        with pool_manager.get_app_connection() as app_conn:
            with app_conn.transaction():
                if tenant_id:
                    with app_conn.cursor() as cur:
                        cur.execute(
                            "SELECT set_config('app.current_tenant_id', %s, true)",
                            (tenant_id.strip(),),
                        )
                yield app_conn

    def send_invitation_email(
        self,
        tenant_id: str,
        recipient_email: str,
        raw_token: str,
        invitation_id: str,
        case_id: str,
        invite_url: str,
        tenant_trade_name: str,
        expires_at: datetime,
        conn: Optional[psycopg.Connection] = None,
    ) -> OutboxMessage:
        active_conn = conn or get_current_tenant_connection()
        if active_conn is None:
            raise RuntimeError(
                "TRANSACTION_REQUIRED: send_invitation_email must run inside an active database transaction"
            )

        outbox_id = f"out_{uuid.uuid4().hex}"
        clean_recipient = recipient_email.strip().lower()
        subject = f"You are invited to onboard with {tenant_trade_name}"
        body_text = (
            f"Hello,\n\n"
            f"You have been invited to complete your wealth onboarding with {tenant_trade_name}.\n"
            f"Please click the link below to accept your invitation:\n\n"
            f"{invite_url}\n\n"
            f"This link expires at {expires_at.isoformat()}.\n\n"
            f"If you did not expect this invitation, you can safely ignore this email."
        )
        body_html = (
            f"<p>Hello,</p>"
            f"<p>You have been invited to complete your wealth onboarding with <strong>{tenant_trade_name}</strong>.</p>"
            f"<p><a href=\"{invite_url}\" style=\"display:inline-block;padding:10px 20px;background:#1e40af;color:white;border-radius:6px;text-decoration:none;\">Accept Invitation</a></p>"
            f"<p><small>Or copy this link: {invite_url}</small></p>"
            f"<p><small>Expires at: {expires_at.isoformat()}</small></p>"
        )
        now_dt = datetime.now(timezone.utc)
        metadata = {"expires_at": expires_at.isoformat(), "invite_url": invite_url}

        with active_conn.cursor() as cur:
            cur.execute(
                """
                INSERT INTO auth.invitation_outbox (
                    outbox_id, tenant_id, invitation_id, case_id, recipient_email,
                    subject, body_text, body_html, raw_token, metadata, created_at
                ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s::jsonb, %s)
                RETURNING outbox_id, tenant_id, invitation_id, case_id, recipient_email,
                          subject, body_text, body_html, raw_token, metadata, created_at
                """,
                (
                    outbox_id,
                    tenant_id,
                    invitation_id,
                    case_id,
                    clean_recipient,
                    subject,
                    body_text,
                    body_html,
                    raw_token,
                    json.dumps(metadata),
                    now_dt,
                ),
            )
            row = cur.fetchone()
        return _row_to_outbox_message(row)

    def get_message_for_invitation(
        self,
        tenant_id: str,
        invitation_id: str,
        conn: Optional[psycopg.Connection] = None,
    ) -> Optional[OutboxMessage]:
        with self._query_conn(conn=conn, tenant_id=tenant_id) as qconn:
            with qconn.cursor() as cur:
                cur.execute(
                    """
                    SELECT outbox_id, tenant_id, invitation_id, case_id, recipient_email,
                           subject, body_text, body_html, raw_token, metadata, created_at
                      FROM auth.invitation_outbox
                     WHERE tenant_id = %s AND invitation_id = %s
                     ORDER BY created_at DESC, outbox_id DESC
                     LIMIT 1
                    """,
                    (tenant_id, invitation_id),
                )
                row = cur.fetchone()
                if not row:
                    return None
                return _row_to_outbox_message(row)

    def list_messages(
        self,
        tenant_id: Optional[str] = None,
        recipient_email: Optional[str] = None,
        case_id: Optional[str] = None,
        conn: Optional[psycopg.Connection] = None,
    ) -> List[Dict[str, Any]]:
        clauses: List[str] = []
        params: List[Any] = []
        if tenant_id:
            clauses.append("tenant_id = %s")
            params.append(tenant_id)
        if recipient_email:
            clauses.append("lower(btrim(recipient_email)) = %s")
            params.append(recipient_email.strip().lower())
        if case_id:
            clauses.append("case_id = %s")
            params.append(case_id)

        where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        sql = f"""
            SELECT outbox_id, tenant_id, invitation_id, case_id, recipient_email,
                   subject, body_text, body_html, raw_token, metadata, created_at
              FROM auth.invitation_outbox
              {where_sql}
             ORDER BY created_at DESC, outbox_id DESC
        """
        with self._query_conn(conn=conn, tenant_id=tenant_id) as qconn:
            with qconn.cursor() as cur:
                cur.execute(sql, tuple(params))
                rows = cur.fetchall()
        return [asdict(_row_to_outbox_message(r)) for r in rows]

    def get_latest_token_for(
        self,
        recipient_email: Optional[str] = None,
        case_id: Optional[str] = None,
        tenant_id: Optional[str] = None,
        conn: Optional[psycopg.Connection] = None,
    ) -> Optional[str]:
        messages = self.list_messages(
            tenant_id=tenant_id,
            recipient_email=recipient_email,
            case_id=case_id,
            conn=conn,
        )
        if messages:
            return messages[0]["raw_token"]
        return None

    def clear(
        self,
        tenant_id: Optional[str] = None,
        conn: Optional[psycopg.Connection] = None,
    ) -> None:
        try:
            with self._query_conn(conn=conn, tenant_id=tenant_id) as qconn:
                with qconn.cursor() as cur:
                    if tenant_id:
                        cur.execute(
                            "DELETE FROM auth.invitation_outbox WHERE tenant_id = %s",
                            (tenant_id,),
                        )
                    else:
                        cur.execute("DELETE FROM auth.invitation_outbox")
        except RuntimeError:
            # Pool not initialized yet
            pass


# Global singleton instance (stateless; all state lives in PostgreSQL)
local_outbox = LocalOutboxService()
