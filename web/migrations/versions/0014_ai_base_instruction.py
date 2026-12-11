"""AIモデル接続とAI相談にベース指示と往復上限を追加する（Issue #424）。

接続側は任意設定（NULL＝空欄で、相談では既定文・既定上限を使う）。
相談側は実際に使った指示文と往復上限の控えで、実行開始時に
確定させる（空欄接続では既定文・既定上限が入る）。控えは
ユーザー表示しない。
"""
from alembic import op

revision = "0014_ai_base_instruction"
down_revision = "0013_ai_sampling_params"
branch_labels = None
depends_on = None

_COLUMNS = (
    ("base_instruction", "text"),
    ("max_tool_rounds", "integer"),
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
