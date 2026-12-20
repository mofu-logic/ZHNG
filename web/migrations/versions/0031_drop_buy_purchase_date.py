"""buy_lots.purchase_date を削除する（カラム棚卸し、#441）。

旧「買付日」列で、全行NULL。現行は executed_date（約定日）が正で、
読み書きは残っていない。API入出力フィールド（BuyIn / BuyOut）と
旧クライアント互換フォールバックも同じ変更で完全削除する。
baseline 0001 のバックフィル（purchase_date -> executed_date）は
履歴として残し、最終形ではこのリビジョンで列だけを落とす。
downgrade は列だけを空で戻し、値は復元しない。
"""
from alembic import op

revision = "0031_drop_buy_purchase_date"
down_revision = "0030_drop_unused_columns_a"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        "ALTER TABLE buy_lots"
        " DROP COLUMN IF EXISTS purchase_date"
    )


def downgrade() -> None:
    op.execute(
        "ALTER TABLE buy_lots"
        " ADD COLUMN IF NOT EXISTS purchase_date date"
    )
