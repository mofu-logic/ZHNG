"""投資信託の保有テーブルを追加する（Issue #90）。

非上場の一般投資信託を、ファンド×証券会社×口座区分ごとに1行で持つ。
基準価額は1万口あたりの手入力値で、基準日とあわせて保持する。
自動取得は行わない（ADR 035）。
"""
from alembic import op

revision = "0044_investment_trusts"
down_revision = "0043_remove_fetch_start_time"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        "CREATE TABLE IF NOT EXISTS investment_trusts("
        " id serial PRIMARY KEY,"
        " fund_name text NOT NULL,"
        " broker text NOT NULL,"
        " account_type text NOT NULL DEFAULT '特定'"
        "   CHECK (account_type IN ('特定', 'NISA', '普通')),"
        " units bigint NOT NULL CHECK (units >= 0),"
        " base_price_yen numeric NOT NULL CHECK (base_price_yen >= 0),"
        " base_date date NOT NULL,"
        " acquisition_amount_yen bigint NOT NULL"
        "   CHECK (acquisition_amount_yen >= 0),"
        " monthly_distribution_yen bigint NOT NULL DEFAULT 0"
        "   CHECK (monthly_distribution_yen >= 0),"
        " UNIQUE (fund_name, broker, account_type))"
    )


def downgrade() -> None:
    op.execute("DROP TABLE IF EXISTS investment_trusts")
