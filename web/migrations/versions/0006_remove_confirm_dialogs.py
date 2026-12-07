"""確認ダイアログ表示設定（confirm_dialogs_enabled）の保存行を削除する（Issue #295）。

確認ダイアログは常時表示に統一され、設定項目自体が廃止されたため、
settings テーブルに残っている既存の confirm_dialogs_enabled 行を削除する。
"""
from alembic import op

revision = "0006_remove_confirm_dialogs"
down_revision = "0005_candidate_priority"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # 冪等な形にする（行が無ければ何もしない DELETE）。
    op.execute(
        "DELETE FROM settings WHERE key = 'confirm_dialogs_enabled'"
    )


def downgrade() -> None:
    # 廃止した設定値は復元しない（確認ダイアログは常時表示）。
    pass
