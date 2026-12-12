"""dividend_changes.changed_at を削除する（メンテナンス第3回、#441）。

書き込みは DEFAULT now() のみで、読み出しはどこにも無いことを
棚卸しで確認済み。本番でも件数と NULL 状況だけを確認した
（値は読んでいない）。downgrade は列を戻すが、値は復元しない。
"""
from alembic import op

revision = "0015_drop_changed_at"
down_revision = "0014_ai_base_instruction"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        "ALTER TABLE dividend_changes DROP COLUMN IF EXISTS changed_at"
    )


def downgrade() -> None:
    op.execute(
        "ALTER TABLE dividend_changes"
        " ADD COLUMN IF NOT EXISTS changed_at timestamptz DEFAULT now()"
    )
