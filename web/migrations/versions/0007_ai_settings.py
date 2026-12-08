"""AIモデル接続とAIスキルのテーブルを追加する（Issue #75 第1段）。"""
from alembic import op

revision = "0007_ai_settings"
down_revision = "0006_remove_confirm_dialogs"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        "CREATE TABLE IF NOT EXISTS ai_connections("
        " id serial PRIMARY KEY, name text NOT NULL,"
        " endpoint text NOT NULL, api_key text, model text NOT NULL)"
    )
    op.execute(
        "CREATE TABLE IF NOT EXISTS ai_skills("
        " id serial PRIMARY KEY, markdown text NOT NULL)"
    )


def downgrade() -> None:
    op.execute("DROP TABLE IF EXISTS ai_skills")
    op.execute("DROP TABLE IF EXISTS ai_connections")
