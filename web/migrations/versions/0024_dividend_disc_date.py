"""配当予想の開示日列を追加する（Issue #502）。

配当予想の正をJ-Quants財務サマリーの最新予想へ切り替えるため、
配当・優待マスタと日次スナップショットに開示日を保持し、画面・
AI文脈で予想であること・開示日・12週間遅延を明示できるように
する。既存行はNULLのまま（次回反映で入る）。
"""
from alembic import op

revision = "0024_dividend_disc_date"
down_revision = "0023_quotation_imports"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # dividend_benefits は 0039 で廃止されるため、stamp を戻して
    # 当て直す場合はテーブルが無いことがある（冪等）。
    op.execute(
        "DO $$ BEGIN"
        " IF EXISTS (SELECT 1 FROM information_schema.tables"
        " WHERE table_name = 'dividend_benefits') THEN"
        " ALTER TABLE dividend_benefits"
        " ADD COLUMN IF NOT EXISTS dividend_disc_date date;"
        " END IF; END $$")
    op.execute(
        "ALTER TABLE daily_snapshots"
        " ADD COLUMN IF NOT EXISTS dividend_disc_date date")


def downgrade() -> None:
    op.execute(
        "DO $$ BEGIN"
        " IF EXISTS (SELECT 1 FROM information_schema.tables"
        " WHERE table_name = 'dividend_benefits') THEN"
        " ALTER TABLE dividend_benefits"
        " DROP COLUMN IF EXISTS dividend_disc_date;"
        " END IF; END $$")
    op.execute(
        "ALTER TABLE daily_snapshots"
        " DROP COLUMN IF EXISTS dividend_disc_date")
