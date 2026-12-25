"""AIモデル接続に表示順（sort_order）を追加する（Issue #763）。

既存行は現行の登録順（id順）で採番し、移行直後の見え方と
AIを選ぶ画面の初期選択が変わらないようにする。新規追加は末尾
（アプリ側で max+1）。列の既定値 0 は、sort_order を指定しない
直接INSERTでも壊れないためのもので、同値の行は id 順で並ぶ
（ORDER BY sort_order, id。接続名は一意でないため）。

downgrade は列ごと落とす（設定した並び順は復元しない）。
"""
from alembic import op

revision = "0055_ai_connection_sort_order"
down_revision = "0054_broker_sort_order"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        "ALTER TABLE ai_connections ADD COLUMN IF NOT EXISTS"
        " sort_order integer NOT NULL DEFAULT 0"
    )
    op.execute(
        "UPDATE ai_connections SET sort_order = ranked.rn - 1 FROM ("
        " SELECT id, row_number() OVER (ORDER BY id) AS rn"
        " FROM ai_connections) ranked"
        " WHERE ai_connections.id = ranked.id"
    )


def downgrade() -> None:
    op.execute(
        "ALTER TABLE ai_connections DROP COLUMN IF EXISTS sort_order")
