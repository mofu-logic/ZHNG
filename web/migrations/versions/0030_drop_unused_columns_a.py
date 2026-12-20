"""未使用カラム2列を削除する（カラム棚卸し、#441）。

ai_connections.base_instruction は接続ごとのプロンプト廃止後も
列だけ残り、全行NULLで読み書きが無い。
stocks.industry_fetched_on は業種反映時の出典基準日の書き込み
のみが残り、読み取りが無い。業種そのものの反映は従来どおり
続ける。ai_consultations.base_instruction（実際に使った固定
system の控え）は現役のため残す。
downgrade は列だけを空で戻し、値は復元しない。
"""
from alembic import op

revision = "0030_drop_unused_columns_a"
down_revision = "0029_current_price_index"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        "ALTER TABLE ai_connections"
        " DROP COLUMN IF EXISTS base_instruction"
    )
    op.execute(
        "ALTER TABLE stocks"
        " DROP COLUMN IF EXISTS industry_fetched_on"
    )


def downgrade() -> None:
    op.execute(
        "ALTER TABLE ai_connections"
        " ADD COLUMN IF NOT EXISTS base_instruction text"
    )
    op.execute(
        "ALTER TABLE stocks"
        " ADD COLUMN IF NOT EXISTS industry_fetched_on date"
    )
