"""AI相談のフェーズ分離（Issue #407）の列を追加する。

接続側はトグル（既定OFF）。相談側は実行時に使った有効／無効の
控えと、実行中の段階・計画・計算一覧（式と結果）の控え。
"""
from alembic import op

revision = "0016_ai_phase_separation"
down_revision = "0015_drop_changed_at"
branch_labels = None
depends_on = None


def upgrade() -> None:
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
    for name in ("current_phase", "plan_text", "calculation_text"):
        op.execute(
            f"ALTER TABLE ai_consultations"
            f" ADD COLUMN IF NOT EXISTS {name} text"
        )


def downgrade() -> None:
    for name in ("calculation_text", "plan_text", "current_phase",
                 "phase_separation_enabled"):
        op.execute(
            f"ALTER TABLE ai_consultations DROP COLUMN IF EXISTS {name}"
        )
    op.execute(
        "ALTER TABLE ai_connections"
        " DROP COLUMN IF EXISTS phase_separation_enabled"
    )
