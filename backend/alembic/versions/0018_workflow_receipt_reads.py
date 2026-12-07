"""Reauthorised original-receipt reads for generated workflow drafts."""
import hashlib
from pathlib import Path
from alembic import op
revision = '0018'
down_revision = '0017'
branch_labels = None
depends_on = None

def execute(name, digest):
    content = (Path(__file__).parent / name).read_text()
    if hashlib.sha256(content.encode()).hexdigest() != digest:
        raise ValueError('Migration 0018 checksum mismatch')
    with op.get_bind().connection.dbapi_connection.cursor() as cur:
        cur.execute(content)

def upgrade():
    execute('0018_workflow_receipt_reads.sql', '3668126f1f309ecc78d98e6cd90efd3501a36ccdcdd74d84025bc3e12b0ba33e')

def downgrade():
    execute('0018_workflow_receipt_reads_down.sql', '0b607aa6f93c565e9c7914c325cdba1bfc0c0f38c11e2dbe7319534b2be1c06f')
