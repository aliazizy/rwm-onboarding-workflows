"""Shared upload validation without transient PostgreSQL writes for Azure bytes."""
import hashlib
from pathlib import Path
from alembic import op
revision = "0013"
down_revision = "0012"
branch_labels = None
depends_on = None

def _execute(filename, checksum):
    content = (Path(__file__).parent / filename).read_text()
    if hashlib.sha256(content.encode()).hexdigest() != checksum:
        raise ValueError("Migration 0013 SQL checksum mismatch")
    with op.get_bind().connection.dbapi_connection.cursor() as cur:
        cur.execute(content)

def upgrade():
    _execute("0013_document_storage_validation.sql", "b81e41a66e82fccf5f4130eed89ed416063207bf6482701d41e5c93933cb5e7b")

def downgrade():
    _execute("0013_document_storage_validation_down.sql", "8d5c3d5aec07c6bdc1d85cb3f66051a8a18d3882b4fa0fc19a31e50236304b36")
