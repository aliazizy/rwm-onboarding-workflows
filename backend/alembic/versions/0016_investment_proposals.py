"""Illustrative onboarding investment proposals with adviser publication."""
import hashlib
from pathlib import Path
from alembic import op
revision = '0016'
down_revision = '0015'
branch_labels = None
depends_on = None

def _execute(name, digest):
    content=(Path(__file__).parent/name).read_text()
    if hashlib.sha256(content.encode()).hexdigest()!=digest:
        raise ValueError('Migration 0016 SQL checksum mismatch')
    with op.get_bind().connection.dbapi_connection.cursor() as cur:cur.execute(content)

def upgrade():_execute('0016_investment_proposals.sql','f87ab0882bf523fb35bdcb78e1d7a22ea14417c372c213718bf96b3b4caf6f11')
def downgrade():_execute('0016_investment_proposals_down.sql','bd2c62403764bfedf9020c63725d20a7abfd4b6e93e054d82f8dc6295e281393')
