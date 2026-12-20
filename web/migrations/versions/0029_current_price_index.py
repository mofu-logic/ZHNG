"""現在値 VIEW 用の部分インデックスを追加する。

current_prices VIEW（0028）は銘柄ごとに終値のある直近行を
DISTINCT ON で取る。daily_snapshots は全銘柄分を日次で蓄積
するため、インデックスが無いと VIEW の参照が全件走査になり、
主要画面が数秒かかる（本番実測で VIEW 全件が約2.7秒）。
終値のある行だけを (code, snap_date DESC) で引ける部分
インデックスを張り、close_price を INCLUDE してインデックス
だけから読める形にすると、VIEW 全件は約0.33秒になる。

本番ではデプロイ後の応急措置として同名インデックスを先に
作成済みのため、IF NOT EXISTS で既存を取り込める形にする。
downgrade はインデックスを落とす。
"""
from alembic import op

revision = "0029_current_price_index"
down_revision = "0028_current_prices_view"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        "CREATE INDEX IF NOT EXISTS"
        " daily_snapshots_current_price_idx"
        " ON daily_snapshots (code, snap_date DESC)"
        " INCLUDE (close_price)"
        " WHERE close_price IS NOT NULL"
    )


def downgrade() -> None:
    op.execute(
        "DROP INDEX IF EXISTS daily_snapshots_current_price_idx"
    )
