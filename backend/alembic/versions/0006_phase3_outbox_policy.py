"""Repair existing Phase 3 databases and fail closed on missing tenant context."""
import hashlib
from pathlib import Path
from alembic import op
revision = "0006"
down_revision = "0005"
branch_labels = None
depends_on = None

def _execute(filename, expected_hash):
    content = (Path(__file__).parent / filename).read_text(encoding="utf-8")
    if hashlib.sha256(content.encode()).hexdigest() != expected_hash:
        raise ValueError("Migration 0006 SQL checksum mismatch")
    with op.get_bind().connection.dbapi_connection.cursor() as cur:
        cur.execute(content)

def upgrade():
    _execute("0006_phase3_outbox_policy.sql", "b22c4b154af52b3992317cd0a17641c0b25dcdcbb43a376211d5ee5e58ae0f2c")

def downgrade():
    _execute("0006_phase3_outbox_policy_down.sql", "cc0022f36772ea51cbd2b58fb156070f3d938b9d39411476f66a5f3875880cd2")
