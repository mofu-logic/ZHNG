"""購入候補に優先度（priority）を追加する。

優先度は A／B／C の3段階で、未設定は NULL とする text 型カラム。
値の検証は API スキーマ側で行うため、DB 側に制約は付けない。
"""
from alembic import op

revision = "0005_candidate_priority"
down_revision = "0004_master_reorg_114"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # baseline と同じく冪等な形にする（alembic_version を落として
    # head を再適用する既存テストの流儀に合わせる）。
    op.execute(
        "ALTER TABLE candidates"
        " ADD COLUMN IF NOT EXISTS priority text"
    )


def downgrade() -> None:
    op.drop_column("candidates", "priority")
