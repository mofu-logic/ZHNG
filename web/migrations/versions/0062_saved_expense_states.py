"""名前をつけて保存した費用（分類ごと）のテーブルを追加する（Issue #856）。

生活費／住居費・個別費用／税・社会保険の各分類で独立に、
保存済み状態（分類・名前・保存日時）と、その項目一覧（種別・
項目名・金額・単位・タイプ・年数・並び順）を丸ごと複製して
持つ。分類は状態側のレコードに持ち、組み合わせを選んで
グラフ描画の元にできる形にする。対象日は持たず、保存日時は
内部の記録として自動で残す。保存名の重複は分類の中でだけ
不可とする（UNIQUE(category, name)）。

完成した行だけ保存するため、金額は NOT NULL とする。単位は
定期的／一度だけでは未設定があり得るため NULL を許し、タイプ・
年数は住居費・個別費用以外では付かないため NULL を許す。
項目は状態の削除で一緒に消える。downgrade はテーブルごと落とす。
"""
from alembic import op

revision = "0062_saved_expense_states"
down_revision = "0061_expense_housing_individual"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        "CREATE TABLE IF NOT EXISTS saved_expense_states("
        " id serial PRIMARY KEY,"
        " category text NOT NULL"
        " CHECK (category IN"
        " ('living_expenses', 'housing_individual',"
        "  'tax_social_insurance')),"
        " name text NOT NULL CHECK (btrim(name) <> ''),"
        " saved_at timestamptz NOT NULL DEFAULT now(),"
        " UNIQUE (category, name))"
    )
    op.execute(
        "CREATE TABLE IF NOT EXISTS saved_expense_state_items("
        " id serial PRIMARY KEY,"
        " state_id integer NOT NULL"
        " REFERENCES saved_expense_states(id) ON DELETE CASCADE,"
        " kind text NOT NULL DEFAULT 'custom',"
        " name text NOT NULL,"
        " amount_yen bigint NOT NULL CHECK (amount_yen >= 0),"
        " period text CHECK (period IN ('monthly', 'annual')),"
        " item_type text"
        " CHECK (item_type IN"
        " ('periodic', 'until', 'from', 'once')),"
        " years integer CHECK (years >= 1),"
        " sort_order integer NOT NULL DEFAULT 0)"
    )
    op.execute(
        "CREATE INDEX IF NOT EXISTS"
        " saved_expense_state_items_state_id_idx"
        " ON saved_expense_state_items(state_id, sort_order, id)"
    )


def downgrade() -> None:
    op.execute("DROP TABLE IF EXISTS saved_expense_state_items")
    op.execute("DROP TABLE IF EXISTS saved_expense_states")
