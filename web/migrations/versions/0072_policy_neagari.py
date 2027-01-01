"""方針の保存値の表記を「値上がり」から「値上り」に置換する（Issue #1017）。

表示領域を節約するため方針の語彙を変更し、既存 DB の保存値
（stock_judgments.policy）も新表記に統一する。複合値
（値上がり・配当 等）も部分文字列置換で置き換える。
判断メモ等の自由文は書き換えない。

downgrade は逆向きの部分文字列置換で旧表記に戻す。
"""
from alembic import op

revision = "0072_policy_neagari"
down_revision = "0071_annual_income"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        "UPDATE stock_judgments"
        " SET policy = replace(policy, '値上がり', '値上り')"
        " WHERE policy LIKE '%値上がり%'"
    )


def downgrade() -> None:
    op.execute(
        "UPDATE stock_judgments"
        " SET policy = replace(policy, '値上り', '値上がり')"
        " WHERE policy LIKE '%値上り%'"
    )
