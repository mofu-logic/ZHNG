"""配当予想記録を対象期間ごとに分け、未定を区別する（Issue #538）。

記録の同一性を開示単位（disclosure_key 一意）から「開示＋対象
期間」へ変え、1開示に当期・翌期両方の予想がある場合に両方
記録できるようにする。対象期間が特定できない行（取得・抽出の
失敗など）も同じ開示では1件だけに保つため、一意索引は
NULLS NOT DISTINCT とする。

あわせて、他の検証を通った「未定」を状態 undetermined として
記録できるようにする。既存行のうち、未定だけが理由で rejected
になっていた行は undetermined へ移し、他の検証落ちも重なって
いた行は rejected のまま残す（is_undetermined は保持）。

downgrade は undetermined を rejected へ戻し、開示単位の一意制約
へ戻す。期ごとに分けた記録が既にある場合は一意制約を戻せず
失敗する。その場合の巻き戻しはバックアップからの復元で行う。
"""
from alembic import op

revision = "0058_ir_dividend_periods"
down_revision = "0057_ir_dividend_forecast"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        "ALTER TABLE ir_dividend_forecast_records"
        " DROP CONSTRAINT IF EXISTS"
        " ir_dividend_forecast_records_disclosure_key_key"
    )
    op.execute(
        "CREATE UNIQUE INDEX IF NOT EXISTS"
        " ir_dividend_forecast_records_disclosure_period_uidx"
        " ON ir_dividend_forecast_records"
        " (disclosure_key, period_end_date) NULLS NOT DISTINCT"
    )
    op.execute(
        "ALTER TABLE ir_dividend_forecast_records"
        " DROP CONSTRAINT IF EXISTS"
        " ir_dividend_forecast_records_status_check"
    )
    op.execute(
        "ALTER TABLE ir_dividend_forecast_records"
        " ADD CONSTRAINT ir_dividend_forecast_records_status_check"
        " CHECK (status IN"
        " ('recorded', 'undetermined', 'rejected', 'failed'))"
    )
    op.execute(
        "UPDATE ir_dividend_forecast_records"
        " SET status = 'undetermined',"
        " reason = '「未定」開示のため配当予想として使わない"
        "（従来値を残す）',"
        " updated_at = now()"
        " WHERE status = 'rejected' AND is_undetermined"
        " AND reason = '「未定」開示のため配当予想として使わない'"
    )


def downgrade() -> None:
    op.execute(
        "UPDATE ir_dividend_forecast_records"
        " SET status = 'rejected',"
        " reason = '「未定」開示のため配当予想として使わない',"
        " updated_at = now()"
        " WHERE status = 'undetermined'"
    )
    op.execute(
        "ALTER TABLE ir_dividend_forecast_records"
        " DROP CONSTRAINT IF EXISTS"
        " ir_dividend_forecast_records_status_check"
    )
    op.execute(
        "ALTER TABLE ir_dividend_forecast_records"
        " ADD CONSTRAINT ir_dividend_forecast_records_status_check"
        " CHECK (status IN ('recorded', 'rejected', 'failed'))"
    )
    op.execute(
        "DROP INDEX IF EXISTS"
        " ir_dividend_forecast_records_disclosure_period_uidx"
    )
    op.execute(
        "ALTER TABLE ir_dividend_forecast_records"
        " ADD CONSTRAINT"
        " ir_dividend_forecast_records_disclosure_key_key"
        " UNIQUE (disclosure_key)"
    )
