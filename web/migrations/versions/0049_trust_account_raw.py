"""投資信託の口座区分を証券会社の記載そのままの文字列で保持する
（Issue #659）。

投資信託の口座区分は証券会社固有の表記であり、株式側の固定の
許可リスト（ACCOUNT_TYPES）に一致しない値を弾いたり未設定に
寄せたりしない。investment_trusts の許可リストCHECK制約を
外し、最大100字のCHECK制約に張り替える。株式側（holdings 等）
の許可リストCHECK制約は従来どおり触らない。

既存データはそのまま残す。未設定（NULL）の行も移行で埋めず、
手で直す前提で残す。

downgrade は許可リストCHECK制約を戻さない。証券会社の表記を
持つ行が入っている可能性があり、旧い許可値へ戻すとその行が
制約に反するため（0045 と同じ作法）。最大100字のCHECK制約
だけを外す。
"""
from alembic import op

revision = "0049_trust_account_raw"
down_revision = "0048_trust_empty_fields"
branch_labels = None
depends_on = None

_ALLOWLIST = "investment_trusts_account_type_allowlist"
_MAX_LENGTH = "investment_trusts_account_type_max_length"


def upgrade() -> None:
    op.execute(
        "ALTER TABLE investment_trusts"
        f" DROP CONSTRAINT IF EXISTS {_ALLOWLIST}")
    op.execute(
        "ALTER TABLE investment_trusts"
        f" DROP CONSTRAINT IF EXISTS {_MAX_LENGTH}")
    op.execute(
        "ALTER TABLE investment_trusts"
        f" ADD CONSTRAINT {_MAX_LENGTH}"
        " CHECK (account_type IS NULL"
        " OR char_length(account_type) <= 100)")


def downgrade() -> None:
    # 許可リストCHECK制約は戻さない（モジュール docstring 参照）。
    op.execute(
        "ALTER TABLE investment_trusts"
        f" DROP CONSTRAINT IF EXISTS {_MAX_LENGTH}")
