"""AI相談の収集結果の控え列を追加する（Issue #472）。

フェーズ分離の成果物（計画・収集結果・計算結果）を相談
レコードに保存し、相談ページで見られるようにする。
"""
from alembic import op

revision = "0017_ai_collection_text"
down_revision = "0016_ai_phase_separation"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        "ALTER TABLE ai_consultations"
        " ADD COLUMN IF NOT EXISTS collection_text text"
    )


def downgrade() -> None:
    op.execute(
        "ALTER TABLE ai_consultations"
        " DROP COLUMN IF EXISTS collection_text"
    )
