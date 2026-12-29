"""名前をつけて保存した資産状態のテーブルを追加する（Issue #846）。

保存済み状態（名前・保存日時）と、その項目一覧（分類・種別・
項目名・金額・掛け金・並び順）を丸ごと複製して持つ。対象日は
持たず、保存日時は内部の記録として自動で残す。取り込み時点は
持ち込まない。項目は状態の削除で一緒に消える。
downgrade はテーブルごと落とす。
"""
from alembic import op

revision = "0060_saved_asset_states"
down_revision = "0059_expense_living_category"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        "CREATE TABLE IF NOT EXISTS saved_asset_states("
        " id serial PRIMARY KEY,"
        " name text NOT NULL UNIQUE CHECK (btrim(name) <> ''),"
        " saved_at timestamptz NOT NULL DEFAULT now())"
    )
    op.execute(
        "CREATE TABLE IF NOT EXISTS saved_asset_state_items("
        " id serial PRIMARY KEY,"
        " state_id integer NOT NULL"
        " REFERENCES saved_asset_states(id) ON DELETE CASCADE,"
        " category text NOT NULL"
        " CHECK (category IN ('investing', 'cash', 'pension')),"
        " kind text NOT NULL DEFAULT 'custom',"
        " name text NOT NULL,"
        " amount_yen bigint NOT NULL DEFAULT 0"
        " CHECK (amount_yen >= 0),"
        " monthly_contribution_yen bigint"
        " CHECK (monthly_contribution_yen >= 0),"
        " sort_order integer NOT NULL DEFAULT 0)"
    )
    op.execute(
        "CREATE INDEX IF NOT EXISTS"
        " saved_asset_state_items_state_id_idx"
        " ON saved_asset_state_items(state_id, sort_order, id)"
    )


def downgrade() -> None:
    op.execute("DROP TABLE IF EXISTS saved_asset_state_items")
    op.execute("DROP TABLE IF EXISTS saved_asset_states")
