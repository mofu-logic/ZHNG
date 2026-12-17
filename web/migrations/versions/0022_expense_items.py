"""費用項目のテーブルを追加する（Issue #117）。

費用の基礎値は資産（ADR 018）と同様に共通に持ち、ケースごとに
分けない。分類ごとに枠を分ける形とし、今回は税・社会保険だけ。
初期項目はアプリ側（app.core.expenses.ensure_defaults）が初回
だけ用意する。downgrade はテーブルごと落とす。
"""
from alembic import op

revision = "0022_expense_items"
down_revision = "0021_monthly_contribution"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        "CREATE TABLE IF NOT EXISTS expense_items("
        " id serial PRIMARY KEY,"
        " category text NOT NULL"
        " CHECK (category IN ('tax_social_insurance')),"
        " kind text NOT NULL DEFAULT 'custom',"
        " name text NOT NULL,"
        " amount_yen bigint NOT NULL DEFAULT 0 CHECK (amount_yen >= 0),"
        " period text NOT NULL DEFAULT 'annual'"
        " CHECK (period IN ('monthly', 'annual')),"
        " sort_order integer NOT NULL DEFAULT 0)"
    )


def downgrade() -> None:
    op.execute("DROP TABLE IF EXISTS expense_items")
    op.execute(
        "DELETE FROM settings WHERE key = 'expense_items_initialized'"
    )
