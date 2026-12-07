"""Unique active invitation links and durable expired status updates."""
import hashlib
from pathlib import Path

from alembic import op

revision = "0005"
down_revision = "0004"
branch_labels = None
depends_on = None


def _execute(filename: str, expected_hash: str) -> None:
    content = (Path(__file__).parent / filename).read_text(encoding="utf-8")
    if hashlib.sha256(content.encode("utf-8")).hexdigest() != expected_hash:
        raise ValueError("Migration 0005 SQL checksum mismatch")
    with op.get_bind().connection.dbapi_connection.cursor() as cur:
        cur.execute(content)


def upgrade() -> None:
    _execute("0005_invitation_security.sql", "6261cc440c5c258b42aadf98a6505753f4f8c9d45d9fa10758a5260560da970a")


def downgrade() -> None:
    _execute("0005_invitation_security_down.sql", "b9ed46792024159ec550c5d9163f902d98f12902b318fd1f2fca04597db804d8")
