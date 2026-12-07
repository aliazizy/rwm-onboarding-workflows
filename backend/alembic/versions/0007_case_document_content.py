"""Private document uploads, replacement history, and authorized downloads."""
import hashlib
from pathlib import Path
from alembic import op
revision = "0007"
down_revision = "0006"
branch_labels = None
depends_on = None

def _execute(filename, expected_hash):
    content = (Path(__file__).parent / filename).read_text(encoding="utf-8")
    if hashlib.sha256(content.encode()).hexdigest() != expected_hash:
        raise ValueError("Migration 0007 SQL checksum mismatch")
    with op.get_bind().connection.dbapi_connection.cursor() as cur:
        cur.execute(content)

def upgrade():
    _execute("0007_case_document_content.sql", "640c64ca0b09ab7f19a77798448ce7f5136cc60d910ec407f0f4c217da2ffd1f")

def downgrade():
    _execute("0007_case_document_content_down.sql", "b0218256510431a86a6114154971b6eadd8a2595a100a7d1fbefc660631a9db1")
