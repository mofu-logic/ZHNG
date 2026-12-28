"""証券会社に表示順（sort_order）を追加する（Issue #741）。

既存行は現行の名前順で採番し、移行直後の見え方が変わらないように
する。新規追加は末尾（アプリ側で max+1）。列の既定値 0 は、名前だけ
を指定する直接INSERTでも壊れないためのもので、同値の行は名前順で
並ぶ（ORDER BY sort_order, name）。

downgrade は列ごと落とす（設定した並び順は復元しない）。
"""
from alembic import op

revision = "0054_broker_sort_order"
down_revision = "0053_ir_renderer_flag"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        "ALTER TABLE brokers ADD COLUMN IF NOT EXISTS"
        " sort_order integer NOT NULL DEFAULT 0"
    )
    op.execute(
        "UPDATE brokers SET sort_order = ranked.rn - 1 FROM ("
        " SELECT name, row_number() OVER (ORDER BY name) AS rn"
        " FROM brokers) ranked WHERE brokers.name = ranked.name"
    )


def downgrade() -> None:
    op.execute("ALTER TABLE brokers DROP COLUMN IF EXISTS sort_order")
