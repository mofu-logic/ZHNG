"""公式IR一覧URLに描画取得フラグを追加する（Issue #739）。

静的取得が HTTP 403 でも描画取得（ヘッドレスブラウザ）で読める
サイトがある。403→描画取得で取得確認できたURLは
fetch_via_renderer を立てて保存し、次回以降は最初から描画取得を
使う。既存行は静的取得で確認できたURLなので既定 false のまま。

downgrade はカラムを落とす（次回実行で403から再判定できる）。
"""
from alembic import op

revision = "0053_ir_renderer_flag"
down_revision = "0052_current_indicators_perf"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        "ALTER TABLE ai_ir_list_urls"
        " ADD COLUMN IF NOT EXISTS fetch_via_renderer"
        " boolean NOT NULL DEFAULT false"
    )


def downgrade() -> None:
    op.execute(
        "ALTER TABLE ai_ir_list_urls"
        " DROP COLUMN IF EXISTS fetch_via_renderer"
    )
