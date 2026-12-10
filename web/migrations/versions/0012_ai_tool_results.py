"""web_fetch の取得結果を保存するテーブルを追加する（Issue #395）。"""
from alembic import op

revision = "0012_ai_tool_results"
down_revision = "0011_ai_builtin_tools"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        "CREATE TABLE IF NOT EXISTS ai_tool_results("
        " id serial PRIMARY KEY,"
        " consultation_id integer NOT NULL"
        " REFERENCES ai_consultations(id) ON DELETE CASCADE,"
        " url text,"
        " title text,"
        " content text,"
        " created_at timestamptz NOT NULL DEFAULT now())"
    )


def downgrade() -> None:
    op.execute("DROP TABLE IF EXISTS ai_tool_results")
