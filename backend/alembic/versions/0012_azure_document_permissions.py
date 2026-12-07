"""Close legacy metadata insertion and validate tenant-bound blob references."""
import hashlib
from pathlib import Path
from alembic import op
revision = "0012"
down_revision = "0011"
branch_labels = None
depends_on = None

def _execute(filename, checksum):
    content = (Path(__file__).parent / filename).read_text()
    if hashlib.sha256(content.encode()).hexdigest() != checksum:
        raise ValueError("Migration 0012 SQL checksum mismatch")
    with op.get_bind().connection.dbapi_connection.cursor() as cur:
        cur.execute(content)

def upgrade():
    _execute("0012_azure_document_permissions.sql", "934546211c7a05542a5617c87e9be1e8ad1b93f4acd1f58b3f6ea1a2b0c2b265")

def downgrade():
    _execute("0012_azure_document_permissions_down.sql", "1f23c177ad40d54f4db6f3027d077cc50783424d3331e369d8d6450b3852e610")
