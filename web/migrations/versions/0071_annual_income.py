"""年間収入のテーブルと組み合わせへの追加（Issue #1008）。

- income_items: 現在の年間収入。配当・分配金（kind が
  dividend／distribution）は必須項目として最上部に固定し、
  他は任意項目（custom）でタイプ（item_type）・年数（years）・
  毎月／毎年（period）を持つ。入力途中の任意項目の空欄を
  未設定（NULL）として残すため、金額・単位・タイプ・年数は
  NULL を許す。取り込み時点（imported_at）は配当予想・
  分配金予想の取り込みで記録する。
- saved_income_states／saved_income_state_items: 名前をつけて
  保存した年間収入（資産の保存とは独立）。完成した行だけ
  保存するため金額は NOT NULL とする。
- asset_trend_combinations に income_state_id（保存済み年間
  収入への参照。NULLは「現在の年間収入」。参照先の削除で
  組み合わせは消えず、表示時に戻すため FK は付けない）と、
  配当・分配金の上昇率（初期値0%）を追加する。

downgrade は追加した列とテーブルを落とす。
"""
from alembic import op

revision = "0071_annual_income"
down_revision = "0070_ai_benefit_fetch"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        "CREATE TABLE IF NOT EXISTS income_items("
        " id serial PRIMARY KEY,"
        " kind text NOT NULL DEFAULT 'custom'"
        " CHECK (kind IN ('dividend', 'distribution', 'custom')),"
        " name text NOT NULL DEFAULT '',"
        " amount_yen bigint CHECK (amount_yen >= 0),"
        " period text CHECK (period IN ('monthly', 'annual')),"
        " item_type text"
        " CHECK (item_type IN"
        " ('periodic', 'until', 'from', 'once')),"
        " years integer CHECK (years >= 1),"
        " imported_at timestamptz,"
        " sort_order integer NOT NULL DEFAULT 0)"
    )
    op.execute(
        "CREATE TABLE IF NOT EXISTS saved_income_states("
        " id serial PRIMARY KEY,"
        " name text NOT NULL UNIQUE CHECK (btrim(name) <> ''),"
        " saved_at timestamptz NOT NULL DEFAULT now())"
    )
    op.execute(
        "CREATE TABLE IF NOT EXISTS saved_income_state_items("
        " id serial PRIMARY KEY,"
        " state_id integer NOT NULL"
        " REFERENCES saved_income_states(id) ON DELETE CASCADE,"
        " kind text NOT NULL DEFAULT 'custom'"
        " CHECK (kind IN ('dividend', 'distribution', 'custom')),"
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
        " saved_income_state_items_state_id_idx"
        " ON saved_income_state_items(state_id, sort_order, id)"
    )
    op.execute(
        "ALTER TABLE asset_trend_combinations"
        " ADD COLUMN IF NOT EXISTS income_state_id integer"
        )
    op.execute(
        "ALTER TABLE asset_trend_combinations"
        " ADD COLUMN IF NOT EXISTS dividend_growth_percent"
        " double precision NOT NULL DEFAULT 0"
        " CHECK (dividend_growth_percent BETWEEN -5 AND 20)"
    )
    op.execute(
        "ALTER TABLE asset_trend_combinations"
        " ADD COLUMN IF NOT EXISTS distribution_growth_percent"
        " double precision NOT NULL DEFAULT 0"
        " CHECK (distribution_growth_percent BETWEEN -5 AND 20)"
    )


def downgrade() -> None:
    op.execute(
        "ALTER TABLE asset_trend_combinations"
        " DROP COLUMN IF EXISTS distribution_growth_percent")
    op.execute(
        "ALTER TABLE asset_trend_combinations"
        " DROP COLUMN IF EXISTS dividend_growth_percent")
    op.execute(
        "ALTER TABLE asset_trend_combinations"
        " DROP COLUMN IF EXISTS income_state_id")
    op.execute("DROP TABLE IF EXISTS saved_income_state_items")
    op.execute("DROP TABLE IF EXISTS saved_income_states")
    op.execute("DROP TABLE IF EXISTS income_items")
