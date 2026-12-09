"""AIモデル接続にタイムアウト（timeout_seconds）を追加する。"""
from alembic import op

revision = "0009_ai_connection_timeout"
down_revision = "0008_ai_consultations"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        "ALTER TABLE ai_connections"
        " ADD COLUMN IF NOT EXISTS timeout_seconds"
        " integer NOT NULL DEFAULT 600"
    )


def downgrade() -> None:
    op.execute(
        "ALTER TABLE ai_connections"
        " DROP COLUMN IF EXISTS timeout_seconds"
    )
