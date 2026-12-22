"""夜間バッチ開始時刻設定（fetch_start_time）の保存行を削除する（Issue #637）。

開始時刻は01:00 JST固定となり設定ではなくなったため、settings
テーブルに残っている既存の fetch_start_time 行を削除する。
downgrade は行を戻さない（値は固定時刻で、戻す先の設定が無い）。
"""
from alembic import op

revision = "0043_remove_fetch_start_time"
down_revision = "0042_benefit_arrival_dates"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("DELETE FROM settings WHERE key = 'fetch_start_time'")


def downgrade() -> None:
    pass
