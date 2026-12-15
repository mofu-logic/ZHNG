"""AI相談のフェーズ分離の列を削除する（Issue #472）。

フェーズ分離機能自体を外すため、接続側のトグル列と相談側の
控え・成果物の列（全6列）を削除する。本番では接続・相談とも
フェーズ分離の値を持つ行が無いことを確認済み。downgrade は
列だけを空で戻し、値は復元しない。
"""
from alembic import op

revision = "0018_drop_ai_phase_separation"
down_revision = "0017_ai_collection_text"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        "ALTER TABLE ai_connections"
        " DROP COLUMN IF EXISTS phase_separation_enabled"
    )
    for name in ("phase_separation_enabled", "current_phase",
                 "plan_text", "collection_text", "calculation_text"):
        op.execute(
            f"ALTER TABLE ai_consultations DROP COLUMN IF EXISTS {name}"
        )


def downgrade() -> None:
    op.execute(
        "ALTER TABLE ai_connections"
        " ADD COLUMN IF NOT EXISTS phase_separation_enabled"
        " boolean NOT NULL DEFAULT false"
    )
    op.execute(
        "ALTER TABLE ai_consultations"
        " ADD COLUMN IF NOT EXISTS phase_separation_enabled"
        " boolean NOT NULL DEFAULT false"
    )
    for name in ("current_phase", "plan_text", "collection_text",
                 "calculation_text"):
        op.execute(
            f"ALTER TABLE ai_consultations"
            f" ADD COLUMN IF NOT EXISTS {name} text"
        )
