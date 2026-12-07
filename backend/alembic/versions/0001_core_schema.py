"""Baseline core schema migration (0001).

Applies database/01_core_schema.sql as an immutable, transactional baseline.
Verified against SHA-256 checksum 40b07e2bbbf2d10e2495f715c14b2f17b655657edda76fafc6d6edc4e1488b7b.
Cluster roles are bootstrapped outside Alembic.
"""
import hashlib
from pathlib import Path
from alembic import op

# revision identifiers, used by Alembic.
revision = "0001"
down_revision = None
branch_labels = None
depends_on = None

EXPECTED_BASELINE_SHA256 = (
    "40b07e2bbbf2d10e2495f715c14b2f17b655657edda76fafc6d6edc4e1488b7b"
)


def upgrade() -> None:
    # Locate packaged baseline SQL
    sql_path = Path(__file__).parent / "0001_core_schema.sql"
    if not sql_path.exists():
        # Fallback to repo root if run from different context
        sql_path = Path(__file__).parents[3] / "database" / "01_core_schema.sql"

    if not sql_path.exists():
        raise FileNotFoundError(f"Baseline schema file not found at {sql_path}")

    sql_content = sql_path.read_text(encoding="utf-8")
    actual_hash = hashlib.sha256(sql_content.encode("utf-8")).hexdigest()

    if actual_hash != EXPECTED_BASELINE_SHA256:
        raise ValueError(
            f"Baseline SQL hash mismatch! Expected {EXPECTED_BASELINE_SHA256}, got {actual_hash}. "
            "The baseline schema is immutable and must not be altered."
        )

    # Execute inside the active transaction on the raw connection
    bind = op.get_bind()
    raw_conn = bind.connection.dbapi_connection
    with raw_conn.cursor() as cur:
        cur.execute(sql_content)


def downgrade() -> None:
    raise RuntimeError(
        "Baseline schema revision 0001 cannot be automatically downgraded. "
        "To reset the database, drop and recreate it."
    )
