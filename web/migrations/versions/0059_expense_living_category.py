"""費用項目の分類に生活費を追加する（Issue #822）。

expense_items.category の CHECK 制約を広げ、生活費
（living_expenses）を入れられるようにする。既存行（税・社会保険）
はそのまま残る。生活費の初期項目は用意せず、空から任意項目を
足す形のため、データの投入は行わない。

downgrade は生活費の行を削除してから制約を税・社会保険だけに
戻す（生活費の行が残ると制約を戻せないため）。
"""
from alembic import op

revision = "0059_expense_living_category"
down_revision = "0058_ir_dividend_periods"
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
        " ('living_expenses', 'tax_social_insurance'))"
    )


def downgrade() -> None:
    op.execute(
        "DELETE FROM expense_items WHERE category = 'living_expenses'")
    op.execute(
        "ALTER TABLE expense_items"
        " DROP CONSTRAINT IF EXISTS expense_items_category_check"
    )
    op.execute(
        "ALTER TABLE expense_items"
        " ADD CONSTRAINT expense_items_category_check"
        " CHECK (category IN ('tax_social_insurance'))"
    )
