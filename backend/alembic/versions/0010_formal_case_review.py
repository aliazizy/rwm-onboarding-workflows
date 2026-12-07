"""Formal review assignments, corrections, resubmission and independent approval."""
import hashlib
from pathlib import Path
from alembic import op
revision = "0010"
down_revision = "0009"
branch_labels = None
depends_on = None

def _execute(filename, checksum):
    content = (Path(__file__).parent / filename).read_text()
    if hashlib.sha256(content.encode()).hexdigest() != checksum:
        raise ValueError("Migration 0010 SQL checksum mismatch")
    with op.get_bind().connection.dbapi_connection.cursor() as cur:
        cur.execute(content)

def upgrade():
    _execute("0010_formal_case_review.sql", "a7c42c1acd5ec4896b0cdb19bcc5b9d52d45280c8c23340980d5733edf209a46")

def downgrade():
    _execute("0010_formal_case_review_down.sql", "ab3d21ae7d247947bdb53dc4de71354ce5c12990ca9862471072e2cd96e01c2b")
