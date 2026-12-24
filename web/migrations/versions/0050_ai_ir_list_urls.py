"""保有株のニュースで公式IR一覧URLを保持するテーブルを追加する
（Issue #665）。

銘柄ごとに1行、確認できた公式IR一覧URLと、見つけた日時・最後に
取得できた日時・連続失敗回数を持つ。次回からは保存済みURLを先に
取得して成否を判定し、一時障害が2回続いたとき（404／410はその場）
だけ探し直して、取得確認できた新しいURLで置き換える。保有しなく
なった銘柄の行も消さない（再保有時に再利用できるため）。

downgrade はテーブルごと落とす（URLは再実行で探し直せる）。
"""
from alembic import op

revision = "0050_ai_ir_list_urls"
down_revision = "0049_trust_account_raw"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        "CREATE TABLE IF NOT EXISTS ai_ir_list_urls("
        " code text PRIMARY KEY,"
        " list_url text NOT NULL,"
        " found_at timestamptz,"
        " last_success_at timestamptz,"
        " consecutive_failures integer NOT NULL DEFAULT 0)"
    )


def downgrade() -> None:
    op.execute("DROP TABLE IF EXISTS ai_ir_list_urls")
