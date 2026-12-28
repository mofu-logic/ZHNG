"""企業IR開示から拾った配当予想の記録テーブルを追加する（Issue #538）。

第一段階は記録だけを行い、表示・計算には使わない。抽出の正確さの
実績が取れたら、採用有効化の次段階で表示入口の上書き層にする。
発見経路（サマリー「保有株のニュース」、将来の専用巡回）は来歴
テーブルに分け、同じ開示を2経路で見つけても記録は1件に保つ。

downgrade はテーブルごと落とす（記録した抽出結果は復元しない）。
"""
from alembic import op

revision = "0057_ir_dividend_forecast"
down_revision = "0056_ai_screening_latest"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        "CREATE TABLE IF NOT EXISTS ir_dividend_forecast_records("
        " id serial PRIMARY KEY,"
        " code text NOT NULL,"
        " disclosure_key text NOT NULL UNIQUE,"
        " headline text,"
        " list_url text,"
        " pdf_url text,"
        " disclosure_date date,"
        " period_end_date date,"
        " interim_dividend numeric,"
        " year_end_dividend numeric,"
        " annual_dividend numeric,"
        " annual_is_calculated boolean NOT NULL DEFAULT false,"
        " special_dividend numeric,"
        " is_undetermined boolean NOT NULL DEFAULT false,"
        " is_no_dividend boolean NOT NULL DEFAULT false,"
        " evidence text,"
        " status text NOT NULL"
        "  CHECK (status IN ('recorded', 'rejected', 'failed')),"
        " reason text,"
        " extracted_at timestamptz,"
        " created_at timestamptz NOT NULL DEFAULT now(),"
        " updated_at timestamptz NOT NULL DEFAULT now())"
    )
    op.execute(
        "CREATE INDEX IF NOT EXISTS"
        " ir_dividend_forecast_records_code_date_idx"
        " ON ir_dividend_forecast_records(code, disclosure_date)"
    )
    op.execute(
        "CREATE TABLE IF NOT EXISTS ir_dividend_forecast_discoveries("
        " id serial PRIMARY KEY,"
        " record_id integer NOT NULL"
        "  REFERENCES ir_dividend_forecast_records(id)"
        "  ON DELETE CASCADE,"
        " discovery_route text NOT NULL,"
        " discovery_run_id bigint,"
        " candidate_disclosure_date date,"
        " discovered_at timestamptz NOT NULL DEFAULT now())"
    )
    op.execute(
        "CREATE UNIQUE INDEX IF NOT EXISTS"
        " ir_dividend_forecast_discoveries_uidx"
        " ON ir_dividend_forecast_discoveries"
        "(record_id, discovery_route, discovery_run_id)"
        " NULLS NOT DISTINCT"
    )


def downgrade() -> None:
    op.execute("DROP TABLE IF EXISTS ir_dividend_forecast_discoveries")
    op.execute("DROP TABLE IF EXISTS ir_dividend_forecast_records")
