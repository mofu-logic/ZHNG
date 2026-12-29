"""費用項目の分類に住居費・個別費用を追加する（Issue #854）。

expense_items.category の CHECK 制約を広げ、住居費・個別費用
（housing_individual）を入れられるようにする。時期によって
かかり方が変わる費用のため、タイプ（item_type：定期的／
期間限定／将来開始／一度だけ）と年数（years）を列として持つ。
グラフ描画で後で使えるよう、タイプ・時期・金額・毎月／毎年を
レコードに持つ形にする。

入力途中の行を残すため、住居費・個別費用では項目名（空文字）・
タイプ・年数・金額・毎月／毎年の空欄を未設定として保存できる。
そのため amount_yen と period の NOT NULL を外す。既存分類
（生活費・税・社会保険）の行は金額・単位が常に入っており、
アプリ側の検証でも必須のまま変えない。既存分類の行に
タイプ・年数は付かない。

downgrade は住居費・個別費用の行を削除してから、列と制約を
戻す（行が残ると NOT NULL と分類の制約を戻せないため）。
"""
from alembic import op

revision = "0061_expense_housing_individual"
down_revision = "0060_saved_asset_states"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        "ALTER TABLE expense_items"
        " DROP CONSTRAINT IF EXISTS expense_items_category_check"
    )
    op.execute(
        "ALTER TABLE expense_items"
        " ADD CONSTRAINT expense_items_category_check"
        " CHECK (category IN"
        " ('living_expenses', 'housing_individual',"
        "  'tax_social_insurance'))"
    )
    op.execute(
        "ALTER TABLE expense_items"
        " ADD COLUMN IF NOT EXISTS item_type text"
        " CHECK (item_type IN"
        " ('periodic', 'until', 'from', 'once'))"
    )
    op.execute(
        "ALTER TABLE expense_items"
        " ADD COLUMN IF NOT EXISTS years integer"
        " CHECK (years >= 1)"
    )
    # 入力途中の行の空欄を未設定（NULL）として残すため。
    # 既定値（0円・円／年）も外す。省略時に初期値で埋めると
    # 未設定と区別できなくなるためで、既存分類はアプリが
    # 金額・単位を明示して入れる。
    op.execute(
        "ALTER TABLE expense_items"
        " ALTER COLUMN amount_yen DROP NOT NULL,"
        " ALTER COLUMN amount_yen DROP DEFAULT"
    )
    op.execute(
        "ALTER TABLE expense_items"
        " ALTER COLUMN period DROP NOT NULL,"
        " ALTER COLUMN period DROP DEFAULT"
    )


def downgrade() -> None:
    op.execute(
        "DELETE FROM expense_items"
        " WHERE category = 'housing_individual'")
    op.execute(
        "ALTER TABLE expense_items"
        " ALTER COLUMN amount_yen SET DEFAULT 0,"
        " ALTER COLUMN amount_yen SET NOT NULL"
    )
    op.execute(
        "ALTER TABLE expense_items"
        " ALTER COLUMN period SET DEFAULT 'annual',"
        " ALTER COLUMN period SET NOT NULL"
    )
    op.execute(
        "ALTER TABLE expense_items DROP COLUMN IF EXISTS years")
    op.execute(
        "ALTER TABLE expense_items DROP COLUMN IF EXISTS item_type")
    op.execute(
        "ALTER TABLE expense_items"
        " DROP CONSTRAINT IF EXISTS expense_items_category_check"
    )
    op.execute(
        "ALTER TABLE expense_items"
        " ADD CONSTRAINT expense_items_category_check"
        " CHECK (category IN"
        " ('living_expenses', 'tax_social_insurance'))"
    )
