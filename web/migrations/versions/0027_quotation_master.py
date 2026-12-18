"""相場表由来マスタ（quotation_master）テーブルを追加する。

株式相場表の見出しから読んだ市場区分・カテゴリ・業種・銘柄名
略称を、市場ごとに最新取り込み分だけ保持する（コード×市場が
主キー）。J-Quants銘柄マスタに無い登録済み銘柄（東証以外・
上場直後など）の市場・業種を埋めるために使う。
downgrade はテーブルごと落とす。
"""
from alembic import op

revision = "0027_quotation_master"
down_revision = "0026_remove_nikkei_snapshots"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        "CREATE TABLE IF NOT EXISTS quotation_master("
        " code text NOT NULL,"
        " market text NOT NULL"
        " CHECK (market IN ('東証', '名証', '福証', '札証')),"
        " segment text,"
        " category text,"
        " industry text,"
        " short_name text,"
        " snap_date date NOT NULL,"
        " PRIMARY KEY (code, market))"
    )


def downgrade() -> None:
    op.execute("DROP TABLE IF EXISTS quotation_master")
