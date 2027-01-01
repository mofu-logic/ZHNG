"""AIでの優待情報取得の実行と結果のテーブルを追加する（Issue #995）。

実行（ai_benefit_fetch_runs）と銘柄ごとの結果
（ai_benefit_fetch_items）を保存し、データ更新画面の再表示で
実行中表示と前回結果が見えるようにする。結果は全対象銘柄分を
保存する（更新成功／なしと判定／確認できず／要確認／取得できず）。
downgrade はテーブルごと落とす（結果は再実行で作り直せる）。
"""
from alembic import op

revision = "0070_ai_benefit_fetch"
down_revision = "0069_trust_daily_records"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        "CREATE TABLE IF NOT EXISTS ai_benefit_fetch_runs("
        " id serial PRIMARY KEY, status text NOT NULL,"
        " connection_id integer, connection_name text, model text,"
        " started_at timestamptz, finished_at timestamptz,"
        " total_count integer NOT NULL DEFAULT 0,"
        " done_count integer NOT NULL DEFAULT 0, error text)"
    )
    op.execute(
        "CREATE TABLE IF NOT EXISTS ai_benefit_fetch_items("
        " id serial PRIMARY KEY,"
        " run_id integer NOT NULL"
        " REFERENCES ai_benefit_fetch_runs(id) ON DELETE CASCADE,"
        " code text NOT NULL, name text, result text NOT NULL,"
        " filled_fields text, benefit_desc text,"
        " benefit_record_months integer[] NOT NULL DEFAULT '{}',"
        " benefit_official_url text, detail text,"
        " created_at timestamptz NOT NULL DEFAULT now())"
    )


def downgrade() -> None:
    op.execute("DROP TABLE IF EXISTS ai_benefit_fetch_items")
    op.execute("DROP TABLE IF EXISTS ai_benefit_fetch_runs")
