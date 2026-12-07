"""Assigned-adviser document decisions and client-visible correction requests."""
import hashlib
from pathlib import Path
from alembic import op
revision = "0008"
down_revision = "0007"
branch_labels = None
depends_on = None

def _execute(filename, expected_hash):
    content = (Path(__file__).parent / filename).read_text(encoding="utf-8")
    if hashlib.sha256(content.encode()).hexdigest() != expected_hash:
        raise ValueError("Migration 0008 SQL checksum mismatch")
    with op.get_bind().connection.dbapi_connection.cursor() as cur:
        cur.execute(content)

def upgrade():
    _execute("0008_case_document_reviews.sql", "d445476dc0af24237559e77ae0a606e7728cce76ee5530fc3a33d5114c6ea681")

def downgrade():
    _execute("0008_case_document_reviews_down.sql", "4b5d6c19b2e3b9f09f9d34f83cef58ec1615cd0da4fe7ed5d286462700f656cd")
