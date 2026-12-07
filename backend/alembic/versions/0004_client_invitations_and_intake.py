"""Client invitations, local outbox, intake draft save, and intake-only enforcement.

Revision ID: 0004
Revises: 0003
Create Date: 2026-10-19
"""
import hashlib
from pathlib import Path

from alembic import op

revision = "0004"
down_revision = "0003"
branch_labels = None
depends_on = None

EXPECTED_UP_SHA256 = "e2255199f48d851a5b4673bfbc8b6bf365b9d9b6a8daecf1733f26c00b3e93bc"
EXPECTED_DOWN_SHA256 = "0da0de0eff763a3fc3a514deb0c6495ffa671239b0cc49f4e7d2019f6202c505"


def _execute(filename: str, expected_hash: str) -> None:
    path = Path(__file__).parent / filename
    if not path.exists():
        path = Path(__file__).parents[3] / "database" / filename
    content = path.read_text(encoding="utf-8")
    actual_hash = hashlib.sha256(content.encode("utf-8")).hexdigest()
    if actual_hash != expected_hash:
        raise ValueError(
            f"Migration 0004 SQL hash mismatch for {filename}! Expected {expected_hash}, got {actual_hash}."
        )
    with op.get_bind().connection.dbapi_connection.cursor() as cur:
        cur.execute(content)


def upgrade() -> None:
    _execute("0004_client_invitations_and_intake.sql", EXPECTED_UP_SHA256)


def downgrade() -> None:
    _execute("0004_client_invitations_and_intake_down.sql", EXPECTED_DOWN_SHA256)
