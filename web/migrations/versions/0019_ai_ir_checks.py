"""インパクトのあるIR発表の実行と結果のテーブルを追加する（Issue #359）。

実行（ai_ir_check_runs）と銘柄ごとの結果（ai_ir_check_items）を
保存し、サマリー再表示で前回結果と実行日時が見えるようにする。
特筆なしの銘柄は保存しない。失敗した銘柄は error 付きで残す。
downgrade はテーブルごと落とす（結果は再実行で作り直せる）。
"""
from alembic import op

revision = "0019_ai_ir_checks"
down_revision = "0018_drop_ai_phase_separation"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        "CREATE TABLE IF NOT EXISTS ai_ir_check_runs("
        " id serial PRIMARY KEY, status text NOT NULL,"
        " connection_id integer, connection_name text, model text,"
        " started_at timestamptz, finished_at timestamptz,"
        " total_count integer NOT NULL DEFAULT 0,"
        " done_count integer NOT NULL DEFAULT 0, error text)"
    )
    op.execute(
        "CREATE TABLE IF NOT EXISTS ai_ir_check_items("
        " id serial PRIMARY KEY,"
        " run_id integer NOT NULL"
        " REFERENCES ai_ir_check_runs(id) ON DELETE CASCADE,"
        " code text NOT NULL, name text, impact text, summary text,"
        " content text, pdf_url text, error text,"
        " created_at timestamptz NOT NULL DEFAULT now())"
    )


def downgrade() -> None:
    op.execute("DROP TABLE IF EXISTS ai_ir_check_items")
    op.execute("DROP TABLE IF EXISTS ai_ir_check_runs")
