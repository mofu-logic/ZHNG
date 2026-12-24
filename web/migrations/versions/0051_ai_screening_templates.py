"""AIスクリーニング専用の要望テンプレートのテーブルを追加する（Issue #667）。

個別銘柄のAI相談の要望テンプレート（ai_request_templates）とは
共有しない。頻繁に使うスクリーニングの要望を名前付きで保存する。

downgrade はテーブルごと落とす（保存した要望は復元しない）。
"""
from alembic import op

revision = "0051_ai_screening_templates"
down_revision = "0050_ai_ir_list_urls"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        "CREATE TABLE IF NOT EXISTS ai_screening_request_templates("
        " id serial PRIMARY KEY, name text NOT NULL,"
        " body text NOT NULL)"
    )


def downgrade() -> None:
    op.execute("DROP TABLE IF EXISTS ai_screening_request_templates")
