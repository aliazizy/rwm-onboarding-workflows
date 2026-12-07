"""Durable governed appointment workflow pilot."""
import hashlib
from pathlib import Path
from alembic import op
revision = '0017'
down_revision = '0016'
branch_labels = None
depends_on = None

def execute(name, digest):
    content = (Path(__file__).parent / name).read_text()
    if hashlib.sha256(content.encode()).hexdigest() != digest:
        raise ValueError('Migration 0017 checksum mismatch')
    with op.get_bind().connection.dbapi_connection.cursor() as cur:
        cur.execute(content)

def upgrade():
    execute('0017_appointment_workflows.sql', 'f61b5b2ab3bde153cb4b2b1ecd6c38ca7b1aaf30807175754e9ac1fb01c41a1f')

def downgrade():
    execute('0017_appointment_workflows_down.sql', 'ad2afc8e4f29d3075ddce7b13604d898bcfa59ffce6e63023459a0e7bd6daa7b')
