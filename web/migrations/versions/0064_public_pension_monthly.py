"""公的年金の受給見込額を年額から月額へ換算する（Issue #865）。

公的年金の amount_yen の意味を、65歳時点の受給見込額（円／年）
から（円／月）へ変える。年金定期便・ねんきんネットの月額を
そのまま入れられる形にするためで、列は追加しない。既存値は
現在の資産（asset_items）と名前付き保存済み
（saved_asset_state_items）の両方を12で割り、四捨五入（円単位）
で月額にする。公的年金以外の金額は変えない。

downgrade は月額を12倍して年額へ戻す。四捨五入で生じた数円の
差（最大6円）は戻らない。
"""
from alembic import op

revision = "0064_public_pension_monthly"
down_revision = "0063_asset_trend_combinations"
branch_labels = None
depends_on = None

_TABLES = ("asset_items", "saved_asset_state_items")


def upgrade() -> None:
    for table in _TABLES:
        # amount_yen は0以上（CHECK）なので、+6して12で割る
        # 整数除算が四捨五入になる。
        op.execute(
            f"UPDATE {table}"
            " SET amount_yen = (amount_yen + 6) / 12"
            " WHERE kind = 'public_pension'"
        )


def downgrade() -> None:
    for table in _TABLES:
        op.execute(
            f"UPDATE {table}"
            " SET amount_yen = amount_yen * 12"
            " WHERE kind = 'public_pension'"
        )
