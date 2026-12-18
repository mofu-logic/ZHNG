"""指標の開示日列とROE列を追加する（Issue #502）。

PBR・自己資本比率・時価総額・ROEをJ-Quants財務サマリーから
計算して反映するため、日次スナップショットにROE（%値）と
項目ごとの根拠開示日を保持し、画面で出典（J-Quants・無料枠
12週間遅延）を明示できるようにする。既存行はNULLのまま
（次回反映で入る）。
"""
from alembic import op

revision = "0025_indicator_disc_dates"
down_revision = "0024_dividend_disc_date"
branch_labels = None
depends_on = None

_COLUMNS = ("pbr_disc_date", "equity_ratio_disc_date",
            "market_cap_disc_date", "roe_disc_date")


def upgrade() -> None:
    op.execute(
        "ALTER TABLE daily_snapshots"
        " ADD COLUMN IF NOT EXISTS roe numeric")
    for column in _COLUMNS:
        op.execute(
            f"ALTER TABLE daily_snapshots"
            f" ADD COLUMN IF NOT EXISTS {column} date")


def downgrade() -> None:
    op.execute(
        "ALTER TABLE daily_snapshots DROP COLUMN IF EXISTS roe")
    for column in _COLUMNS:
        op.execute(
            f"ALTER TABLE daily_snapshots"
            f" DROP COLUMN IF EXISTS {column}")
