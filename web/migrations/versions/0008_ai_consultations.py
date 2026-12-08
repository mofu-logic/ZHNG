"""AI相談レコードのテーブルを追加する（Issue #75 第2段）。"""
from alembic import op

revision = "0008_ai_consultations"
down_revision = "0007_ai_settings"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        "CREATE TABLE IF NOT EXISTS ai_consultations("
        " id serial PRIMARY KEY,"
        " created_at timestamptz NOT NULL DEFAULT now(),"
        " code text NOT NULL,"
        " skill_id integer, skill_name text, skill_markdown text,"
        " connection_id integer, connection_name text, model text,"
        " context text, request text, answer text,"
        " elapsed_seconds double precision,"
        " status text NOT NULL DEFAULT 'running',"
        " error text)"
    )


def downgrade() -> None:
    op.execute("DROP TABLE IF EXISTS ai_consultations")
