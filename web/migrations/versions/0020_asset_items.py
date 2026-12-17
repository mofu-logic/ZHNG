"""資産項目のテーブルを追加する（Issue #117）。

資産は事実として共通に持ち、ケースごとに分けない。初期項目は
アプリ側（app.core.assets.ensure_defaults）が初回だけ用意する。
downgrade はテーブルごと落とす。
"""
from alembic import op

revision = "0020_asset_items"
down_revision = "0019_ai_ir_checks"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        "CREATE TABLE IF NOT EXISTS asset_items("
        " id serial PRIMARY KEY,"
        " category text NOT NULL"
        " CHECK (category IN ('investing', 'cash', 'pension')),"
        " kind text NOT NULL DEFAULT 'custom',"
        " name text NOT NULL,"
        " amount_yen bigint NOT NULL DEFAULT 0 CHECK (amount_yen >= 0),"
        " annual_contribution_yen bigint"
        " CHECK (annual_contribution_yen >= 0),"
        " imported_at timestamptz,"
        " sort_order integer NOT NULL DEFAULT 0)"
    )


def downgrade() -> None:
    op.execute("DROP TABLE IF EXISTS asset_items")
    op.execute(
        "DELETE FROM settings WHERE key = 'asset_items_initialized'"
    )
