"""購入候補に判断更新日（judgment_updated_on）を追加する（Issue #240）。

判断更新日は、方針・メモ・希望購入価格のいずれかが変化した日を
保持する date 型カラム。upgrade ではカラム追加にあわせて、実装
時点でメモが空でない候補（NULL でも空文字でもない行）の判断
更新日を 2026-12-04 で埋める。方針・希望購入価格だけが入って
いてメモが無い行は対象外。
"""
from alembic import op

revision = "0002_judgment_updated_on"
down_revision = "0001_baseline"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # baseline と同じく冪等な形にする（alembic_version を落として
    # head を再適用する既存テストの流儀に合わせる）。
    op.execute(
        "ALTER TABLE candidates"
        " ADD COLUMN IF NOT EXISTS judgment_updated_on date"
    )
    op.execute(
        "UPDATE candidates SET judgment_updated_on = DATE '2026-12-04'"
        " WHERE memo IS NOT NULL AND memo <> ''"
        " AND judgment_updated_on IS NULL"
    )


def downgrade() -> None:
    op.drop_column("candidates", "judgment_updated_on")
