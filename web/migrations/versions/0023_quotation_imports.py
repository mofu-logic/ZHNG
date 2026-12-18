"""株式相場表の取り込み記録テーブルを追加する（Issue #502）。

市場ごとの取り込み成否・件数・失敗理由を残し、サマリー画面で
全市場統一形式で表示する。file_hash は同じファイルの再取り込みを
冪等にするための判定に使う。downgrade はテーブルごと落とす。
"""
from alembic import op

revision = "0023_quotation_imports"
down_revision = "0022_expense_items"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        "CREATE TABLE IF NOT EXISTS quotation_imports("
        " id serial PRIMARY KEY,"
        " market text NOT NULL"
        " CHECK (market IN ('東証', '名証', '福証', '札証')),"
        " snap_date date,"
        " status text NOT NULL CHECK (status IN ('success', 'failed')),"
        " row_count integer NOT NULL DEFAULT 0,"
        " no_trade_count integer NOT NULL DEFAULT 0,"
        " error text,"
        " source text,"
        " file_hash text,"
        " created_at timestamptz NOT NULL DEFAULT now())"
    )
    op.execute(
        "CREATE INDEX IF NOT EXISTS quotation_imports_market_date_idx"
        " ON quotation_imports (market, snap_date)"
    )


def downgrade() -> None:
    op.execute("DROP TABLE IF EXISTS quotation_imports")
