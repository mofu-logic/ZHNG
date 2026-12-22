"""口座区分にNISA成長枠・つみたて枠を追加する（Issue #653 補足）。

口座区分の許可リストの正は app.config.ACCOUNT_TYPES で、この
ファイルへ許可値のリテラルは複写せず実行時に生成する（ADR 007）。
既存DBのCHECK制約は旧い許可値で作られているため、口座区分を
持つ全テーブルで制約を張り替える。投資信託（investment_trusts）
には従来CHECK制約が無かったため、同じ許可リストで付ける。
買い・売り注文はNULL（保有に連動しない印）を従来どおり許す。

downgrade は制約を戻さない。新しい口座区分の行が入っている
可能性があり、旧い許可値へ戻すとその行が制約に反するため。
"""
from alembic import op

from app.config import ACCOUNT_TYPES

revision = "0045_nisa_account_frames"
down_revision = "0044_investment_trusts"
branch_labels = None
depends_on = None

# (テーブル, NULLを許すか)
_TABLES = (
    ("holdings", False),
    ("holding_events", False),
    ("buy_lots", True),
    ("sales", True),
    ("investment_trusts", False),
)


def upgrade() -> None:
    account_type_list = ", ".join(chr(39) + t + chr(39)
                                  for t in ACCOUNT_TYPES)
    for table, nullable in _TABLES:
        name = f"{table}_account_type_allowlist"
        check = f"account_type IN ({account_type_list})"
        if nullable:
            check = f"account_type IS NULL OR {check}"
        op.execute(
            f"ALTER TABLE {table} DROP CONSTRAINT IF EXISTS {name}")
        op.execute(
            f"ALTER TABLE {table} ADD CONSTRAINT {name}"
            f" CHECK ({check})")


def downgrade() -> None:
    pass
