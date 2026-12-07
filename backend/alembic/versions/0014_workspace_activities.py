"""Tasks, notifications and appointments with guarded, case-scoped access."""
import hashlib
from pathlib import Path
from alembic import op
revision = '0014'
down_revision = '0013'
branch_labels = None
depends_on = None

def _execute(name, digest):
    content = (Path(__file__).parent / name).read_text()
    if hashlib.sha256(content.encode()).hexdigest() != digest:
        raise ValueError('Migration 0014 SQL checksum mismatch')
    with op.get_bind().connection.dbapi_connection.cursor() as cur:
        cur.execute(content)

def upgrade():
    _execute('0014_workspace_activities.sql', '1bbb083fcff39b9b1a26d84466577d82941d8619b4c3e88f5ecfe772ee4e56f5')

def downgrade():
    _execute('0014_workspace_activities_down.sql', '73a9883d977231c29e27b71f5a79790221321937739ec11d59e52c821a72f7fb')
