"""資産推移グラフの組み合わせのテーブルを追加する（Issue #860）。

組み合わせは、資産／生活費／住居費・個別費用／税・社会保険の
保存済みへの参照（NULLは「現在の○○」）と試算の前提を持ち、
最大5つまで重ねて描ける。保存済みの内容は複製せず参照のまま
使うため、参照先の削除で組み合わせは消えず、表示時に
「現在の○○」へ戻す（FKのカスケードは付けない。削除された
参照は表示側で検出して知らせる）。編集中の組み合わせは
settings に持つ。downgrade はテーブルごと落とす。
"""
from alembic import op

revision = "0063_asset_trend_combinations"
down_revision = "0062_saved_expense_states"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        "CREATE TABLE IF NOT EXISTS asset_trend_combinations("
        " id serial PRIMARY KEY,"
        " name text NOT NULL CHECK (btrim(name) <> ''),"
        " is_visible boolean NOT NULL DEFAULT true,"
        " asset_state_id integer,"
        " living_expense_state_id integer,"
        " housing_expense_state_id integer,"
        " tax_expense_state_id integer,"
        " start_age integer NOT NULL"
        " CHECK (start_age BETWEEN 20 AND 99),"
        " yield_main_percent double precision NOT NULL"
        " CHECK (yield_main_percent BETWEEN -10 AND 20),"
        " yield_pension_percent double precision NOT NULL"
        " CHECK (yield_pension_percent BETWEEN -10 AND 20),"
        " cash_reserve_yen bigint NOT NULL"
        " CHECK (cash_reserve_yen >= 0),"
        " inflation_living_housing_percent double precision NOT NULL"
        " CHECK (inflation_living_housing_percent"
        " BETWEEN -5 AND 20),"
        " inflation_tax_percent double precision NOT NULL"
        " CHECK (inflation_tax_percent BETWEEN -5 AND 20),"
        " pension_start_age integer NOT NULL"
        " CHECK (pension_start_age BETWEEN 60 AND 75),"
        " contribution_end_age integer NOT NULL"
        " CHECK (contribution_end_age BETWEEN 20 AND 100),"
        " sort_order integer NOT NULL DEFAULT 0)"
    )


def downgrade() -> None:
    op.execute("DROP TABLE IF EXISTS asset_trend_combinations")
