"""Participant commands, local acknowledgements, and complete submission requirements."""
import hashlib
from pathlib import Path
from alembic import op
revision = "0009"
down_revision = "0008"
branch_labels = None
depends_on = None

def _execute(filename, expected_hash):
    content = (Path(__file__).parent / filename).read_text(encoding="utf-8")
    if hashlib.sha256(content.encode()).hexdigest() != expected_hash:
        raise ValueError("Migration 0009 SQL checksum mismatch")
    with op.get_bind().connection.dbapi_connection.cursor() as cur:
        cur.execute(content)

def upgrade():
    _execute("0009_submission_requirements.sql", "c52ded9a04531f34f71462a659b06ab4e1ac52251abbd96f138ac30fa56e3fcb")

def downgrade():
    _execute("0009_submission_requirements_down.sql", "87b27fe6e8390b78659fc45b2d28deb3285f7b836a0c75d7b1858083f40cb8ee")
