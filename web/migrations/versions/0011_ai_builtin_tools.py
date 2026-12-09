"""AIモデル接続にツール有効化、AI相談にツール実行回数を追加する。"""
from alembic import op

revision = "0011_ai_builtin_tools"
down_revision = "0010_ai_request_templates"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        "ALTER TABLE ai_connections"
        " ADD COLUMN IF NOT EXISTS tools_enabled"
        " boolean NOT NULL DEFAULT false"
    )
    op.execute(
        "ALTER TABLE ai_consultations"
        " ADD COLUMN IF NOT EXISTS tool_calls_count"
        " integer NOT NULL DEFAULT 0"
    )


def downgrade() -> None:
    op.execute(
        "ALTER TABLE ai_consultations"
        " DROP COLUMN IF EXISTS tool_calls_count"
    )
    op.execute(
        "ALTER TABLE ai_connections"
        " DROP COLUMN IF EXISTS tools_enabled"
    )
