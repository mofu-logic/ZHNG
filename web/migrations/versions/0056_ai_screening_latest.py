"""AIスクリーニングの直近1回分の結果テーブルを追加する（Issue #769）。

点数と理由は直近の1回だけを残す。実行は単一行
（ai_screening_latest_run、id=1固定）、銘柄ごとの結果は
ai_screening_latest_items に銘柄コードで1行ずつ持つ。次回実行の
開始時に前回分を置き換えるため、履歴は蓄積しない。

銘柄コードに外部キーは付けない。保有銘柄・購入候補から消えた
銘柄の結果も次回実行まで残し、戻れば表示に戻る（Issue #769）。

downgrade はテーブルごと落とす（保存した直近結果は復元しない）。
"""
from alembic import op

revision = "0056_ai_screening_latest"
down_revision = "0055_ai_connection_sort_order"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        "CREATE TABLE IF NOT EXISTS ai_screening_latest_run("
        " id integer PRIMARY KEY CHECK (id = 1),"
        " run_id text NOT NULL, status text NOT NULL,"
        " error text, started_epoch_ms bigint NOT NULL)"
    )
    op.execute(
        "CREATE TABLE IF NOT EXISTS ai_screening_latest_items("
        " code text PRIMARY KEY, position integer NOT NULL UNIQUE,"
        " status text NOT NULL, score double precision, reason text)"
    )


def downgrade() -> None:
    op.execute("DROP TABLE IF EXISTS ai_screening_latest_items")
    op.execute("DROP TABLE IF EXISTS ai_screening_latest_run")
