"""AIモデル接続とAI相談に生成パラメータ4項目を追加する（Issue #416）。

接続側は任意設定（NULL＝未設定で、相談リクエストに含めない）。
相談側は実際に使った設定値の控えで、実行開始時に確定させる。
"""
from alembic import op

revision = "0013_ai_sampling_params"
down_revision = "0012_ai_tool_results"
branch_labels = None
depends_on = None

_COLUMNS = (
    ("temperature", "double precision"),
    ("top_p", "double precision"),
    ("top_k", "integer"),
    ("repeat_penalty", "double precision"),
)


def upgrade() -> None:
    for table in ("ai_connections", "ai_consultations"):
        for name, type_ in _COLUMNS:
            op.execute(
                f"ALTER TABLE {table}"
                f" ADD COLUMN IF NOT EXISTS {name} {type_}"
            )


def downgrade() -> None:
    for table in ("ai_consultations", "ai_connections"):
        for name, _type in reversed(_COLUMNS):
            op.execute(
                f"ALTER TABLE {table} DROP COLUMN IF EXISTS {name}"
            )
