"""日次スナップショットの日経平均（N225）行を削除する。

日経平均の表示・取得を削除したため、daily_snapshots に残る
code = 'N225' の行は用途を失った。銘柄の行には触れず、
N225 行だけを削除する。

downgrade では削除した行を復元できない（値の控えを持たない
ため復元不可）。巻き戻しが必要な場合は、適用前のバックアップ
からの復元で対応する。
"""
from alembic import op

revision = "0026_remove_nikkei_snapshots"
down_revision = "0025_indicator_disc_dates"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("DELETE FROM daily_snapshots WHERE code = 'N225'")


def downgrade() -> None:
    # 削除した N225 行は復元できないため、何もしない。
    pass
