"""Private Azure document storage with guarded PostgreSQL metadata."""
import hashlib
from pathlib import Path
from alembic import op
revision = "0011"
down_revision = "0010"
branch_labels = None
depends_on = None

def _execute(filename, checksum):
    content = (Path(__file__).parent / filename).read_text()
    if hashlib.sha256(content.encode()).hexdigest() != checksum:
        raise ValueError("Migration 0011 SQL checksum mismatch")
    with op.get_bind().connection.dbapi_connection.cursor() as cur:
        cur.execute(content)

def upgrade():
    _execute("0011_azure_document_storage.sql", "aa635cfadad1a0aa558d08b1223c2e2a1ecadb5b020a63be2a1970435bcb6eba")

def downgrade():
    _execute("0011_azure_document_storage_down.sql", "eee87f523024a8745a496464cc32ba5afac21a51a429dea9315e7b6adc1f2b67")
