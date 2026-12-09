"""AI相談の要望テンプレートのテーブルを追加する（Issue #376）。"""
from alembic import op

revision = "0010_ai_request_templates"
down_revision = "0009_ai_connection_timeout"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        "CREATE TABLE IF NOT EXISTS ai_request_templates("
        " id serial PRIMARY KEY, name text NOT NULL,"
        " body text NOT NULL)"
    )


def downgrade() -> None:
    op.execute("DROP TABLE IF EXISTS ai_request_templates")
