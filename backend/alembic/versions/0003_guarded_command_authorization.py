"""Enforce assignment and grant authorization in guarded mutation commands."""
import hashlib
from pathlib import Path

from alembic import op

revision = "0003"
down_revision = "0002"
branch_labels = None
depends_on = None


def _execute(filename: str, expected_hash: str) -> None:
    content = (Path(__file__).parent / filename).read_text(encoding="utf-8")
    if hashlib.sha256(content.encode("utf-8")).hexdigest() != expected_hash:
        raise ValueError("Migration 0003 SQL checksum mismatch")
    with op.get_bind().connection.dbapi_connection.cursor() as cur:
        cur.execute(content)


def upgrade() -> None:
    _execute("0003_guarded_command_authorization.sql", "76492842c7c45c7054f9834d7034877e07dac4ec130e43336f4567f833941a12")


def downgrade() -> None:
    _execute("0003_guarded_command_authorization_down.sql", "39f41badfcc9dd6a14137b7895717b4b6357299421cc5804582a5bfeac2a0a16")
