"""投資信託の取得額を平均取得額へ変える（Issue #653 補足2）。

「取得額」（合計）列を「平均取得額」（1万口あたり）列へ改め、
既存データは平均取得額＝取得額×10,000÷保有口数で変換する。
保有口数が0の行は平均取得額0とする（合計の情報は残らない）。
型は基準価額と同じ numeric（小数を許す）。損益は表示時に
評価額−（保有口数×平均取得額÷10,000）で算出する。

downgrade は取得額＝平均取得額×保有口数÷10,000（四捨五入）で
戻す。変換の端数は失われる。
"""
from alembic import op

revision = "0046_trust_avg_acquisition"
down_revision = "0045_nisa_account_frames"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        "ALTER TABLE investment_trusts"
        " RENAME COLUMN acquisition_amount_yen"
        " TO avg_acquisition_amount_yen")
    op.execute(
        "ALTER TABLE investment_trusts"
        " ALTER COLUMN avg_acquisition_amount_yen TYPE numeric"
        " USING (CASE WHEN units > 0"
        " THEN avg_acquisition_amount_yen * 10000.0 / units"
        " ELSE 0 END)")
    op.execute(
        "DO $$ BEGIN"
        " IF EXISTS (SELECT 1 FROM pg_constraint"
        "  WHERE conname = 'investment_trusts_acquisition_amount_yen_check') THEN"
        "  ALTER TABLE investment_trusts RENAME CONSTRAINT"
        "   investment_trusts_acquisition_amount_yen_check"
        "   TO investment_trusts_avg_acquisition_amount_yen_check;"
        " END IF; END $$")


def downgrade() -> None:
    op.execute(
        "ALTER TABLE investment_trusts"
        " ALTER COLUMN avg_acquisition_amount_yen TYPE bigint"
        " USING round(avg_acquisition_amount_yen * units / 10000)")
    op.execute(
        "ALTER TABLE investment_trusts"
        " RENAME COLUMN avg_acquisition_amount_yen"
        " TO acquisition_amount_yen")
