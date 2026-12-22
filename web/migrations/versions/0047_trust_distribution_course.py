"""投資信託に分配金の取扱いを追加する（Issue #653 補足3）。

同じファンド×証券会社×口座区分でも、分配金受取コースと
再投資コースは別レコードとして持てるよう、分配金の取扱い
（受取／再投資）を列に持ち、一意キーの一部にする。許可リスト
の正は app.config.DISTRIBUTION_COURSES で、リテラルは複写せず
実行時に生成する。既存行は「受取」として移行する（違う場合は
画面の編集で直す）。

downgrade は列を落として旧い一意キーへ戻す。取扱い違いで
重複する行があると旧い一意キーを張れないため、その場合は
失敗する（先に手で整理する）。
"""
from alembic import op

from app.config import DISTRIBUTION_COURSES

revision = "0047_trust_distribution_course"
down_revision = "0046_trust_avg_acquisition"
branch_labels = None
depends_on = None

_OLD_UNIQUE = "investment_trusts_fund_name_broker_account_type_key"
_NEW_UNIQUE = "investment_trusts_fund_broker_account_course_key"


def upgrade() -> None:
    course_list = ", ".join(chr(39) + c + chr(39)
                            for c in DISTRIBUTION_COURSES)
    op.execute(
        "ALTER TABLE investment_trusts"
        " ADD COLUMN IF NOT EXISTS distribution_course text"
        " NOT NULL DEFAULT " + chr(39) + DISTRIBUTION_COURSES[0]
        + chr(39))
    op.execute(
        "ALTER TABLE investment_trusts"
        " DROP CONSTRAINT IF EXISTS"
        " investment_trusts_distribution_course_allowlist")
    op.execute(
        "ALTER TABLE investment_trusts"
        " ADD CONSTRAINT"
        " investment_trusts_distribution_course_allowlist"
        f" CHECK (distribution_course IN ({course_list}))")
    op.execute(
        f"ALTER TABLE investment_trusts"
        f" DROP CONSTRAINT IF EXISTS {_OLD_UNIQUE}")
    op.execute(
        f"ALTER TABLE investment_trusts"
        f" DROP CONSTRAINT IF EXISTS {_NEW_UNIQUE}")
    op.execute(
        f"ALTER TABLE investment_trusts ADD CONSTRAINT {_NEW_UNIQUE}"
        " UNIQUE (fund_name, broker, account_type,"
        " distribution_course)")


def downgrade() -> None:
    op.execute(
        f"ALTER TABLE investment_trusts"
        f" DROP CONSTRAINT IF EXISTS {_NEW_UNIQUE}")
    op.execute(
        "ALTER TABLE investment_trusts"
        " DROP COLUMN IF EXISTS distribution_course")
    op.execute(
        f"ALTER TABLE investment_trusts ADD CONSTRAINT {_OLD_UNIQUE}"
        " UNIQUE (fund_name, broker, account_type)")
