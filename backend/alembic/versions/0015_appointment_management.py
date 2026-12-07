"""Appointment negotiation, session notes and linked follow-ups."""
import hashlib
from pathlib import Path
from alembic import op
revision = '0015'
down_revision = '0014'
branch_labels = None
depends_on = None

def _execute(name, digest):
    content = (Path(__file__).parent / name).read_text()
    if hashlib.sha256(content.encode()).hexdigest() != digest:
        raise ValueError('Migration 0015 SQL checksum mismatch')
    with op.get_bind().connection.dbapi_connection.cursor() as cur:
        cur.execute(content)

def upgrade():
    _execute('0015_appointment_management.sql', '67610f8265c3dddb7ada8b437a739a56895fc5847345b9cea46857982f280add')

def downgrade():
    _execute('0015_appointment_management_down.sql', '8b4ce25699155580afb784950bc444117892e55577166e3206516e1df4ccd304')
