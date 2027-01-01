"""投資信託の日次記録テーブルを追加する（Issue #980）。

資産の推移グラフで投資信託の評価額を日ごとに積み上げるため、
その日の評価額合計と取得額合計を1日1行で残す。基準価額は
自動取得しない（ADR 035）ため過去分は作れず、記録を始めた日
以降だけをグラフに出す。適用時点で保有がある場合は、当日
（JST）の合計を初期記録として入れる。保有が無い場合は記録を
始めない（後から保有を始めたときに記録開始前と混ざらない
ため）。評価額・取得額はファンドごとに
口数×単価÷10,000 を四捨五入した和で、一覧の合計とそろえる。
"""
from alembic import op

revision = "0069_trust_daily_records"
down_revision = "0068_drop_is_holding"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        "CREATE TABLE IF NOT EXISTS investment_trust_daily_records("
        " record_date date PRIMARY KEY,"
        " evaluation_amount_yen bigint NOT NULL"
        "   CHECK (evaluation_amount_yen >= 0),"
        " acquisition_amount_yen bigint NOT NULL"
        "   CHECK (acquisition_amount_yen >= 0))"
    )
    op.execute(
        "INSERT INTO investment_trust_daily_records(record_date,"
        " evaluation_amount_yen, acquisition_amount_yen)"
        " SELECT (now() AT TIME ZONE 'Asia/Tokyo')::date,"
        " COALESCE(SUM(round(units * base_price_yen / 10000)), 0),"
        " COALESCE(SUM(round(units"
        "   * avg_acquisition_amount_yen / 10000)), 0)"
        " FROM investment_trusts"
        " HAVING COUNT(*) > 0"
        " ON CONFLICT (record_date) DO NOTHING"
    )


def downgrade() -> None:
    op.execute("DROP TABLE IF EXISTS investment_trust_daily_records")
