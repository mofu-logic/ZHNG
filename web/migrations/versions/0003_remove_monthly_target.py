"""月あたり所得の目標（target_monthly_income）の保存行を削除する（Issue #88）。

月あたり所得の目標は保存値ではなく、年間配当目標と税率から
再計算する導出値に統一されたため、settings テーブルに残っている
既存の target_monthly_income 行を削除する。
"""
from alembic import op

revision = "0003_remove_monthly_target"
down_revision = "0002_judgment_updated_on"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # 冪等な形にする（行が無ければ何もしない DELETE）。
    op.execute(
        "DELETE FROM settings WHERE key = 'target_monthly_income'"
    )


def downgrade() -> None:
    # 削除した保存値は導出値であり復元しない（表示は再計算で得られる）。
    pass
