"""優待の権利確定月と公式優待ページURLを benefits へ追加する（Issue #579）。

どちらも自動取得できない優待の事実のため、優待の手入力の正で
ある benefits テーブルに持つ。権利確定月は複数月可で、1〜12の
整数配列（昇順・重複なし、未入力は空配列）として保持する。
公式優待ページURLは http／https のみを受け付け、未入力は NULL
とする（検証はAPI側で、DB制約はない。benefit_status と同じ形）。

downgrade は追加した2列を落とす（値は復元しない）。
"""
from alembic import op

revision = "0035_benefit_record_months"
down_revision = "0034_dividend_disc_date_view"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        "ALTER TABLE benefits"
        " ADD COLUMN IF NOT EXISTS benefit_record_months"
        " integer[] NOT NULL DEFAULT '{}',"
        " ADD COLUMN IF NOT EXISTS benefit_official_url text"
    )


def downgrade() -> None:
    op.execute(
        "ALTER TABLE benefits"
        " DROP COLUMN IF EXISTS benefit_record_months,"
        " DROP COLUMN IF EXISTS benefit_official_url"
    )
