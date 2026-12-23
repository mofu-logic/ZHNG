"""投資信託の口座区分・分配金の取扱い・分配金を空にできる（Issue #657）。

投入時に初期値（特定・受取・0円）で埋めず、未設定（NULL）で
登録できるよう、3列の NOT NULL と既定値を外す。既存データは
自動で空に戻さない（既存値はそのまま残す）。

一意キー（fund_name, broker, account_type, distribution_course）
はそのまま残す。PostgreSQL の UNIQUE は既定で NULL 同士を
重複とみなさないため、口座区分・分配金の取扱いのどちらかが
未設定の行は複数並べられ、両方設定済みの同じ組み合わせだけが
重複として弾かれる。

downgrade は NOT NULL と既定値を戻す。未設定の行があると
NOT NULL を張れないため、その場合は失敗する（先に手で
値を入れて整理する）。
"""
from alembic import op

from app.config import ACCOUNT_TYPES, DISTRIBUTION_COURSES

revision = "0048_trust_empty_fields"
down_revision = "0047_trust_distribution_course"
branch_labels = None
depends_on = None

_COLUMNS = ("account_type", "distribution_course",
            "monthly_distribution_yen")


def _allowlist(column, values, *, nullable):
    value_list = ", ".join(chr(39) + v + chr(39) for v in values)
    check = f"{column} IN ({value_list})"
    if nullable:
        check = f"{column} IS NULL OR {check}"
    name = f"investment_trusts_{column}_allowlist"
    op.execute(
        f"ALTER TABLE investment_trusts"
        f" DROP CONSTRAINT IF EXISTS {name}")
    op.execute(
        f"ALTER TABLE investment_trusts ADD CONSTRAINT {name}"
        f" CHECK ({check})")


def upgrade() -> None:
    for column in _COLUMNS:
        op.execute(
            f"ALTER TABLE investment_trusts"
            f" ALTER COLUMN {column} DROP NOT NULL")
        op.execute(
            f"ALTER TABLE investment_trusts"
            f" ALTER COLUMN {column} DROP DEFAULT")
    _allowlist("account_type", ACCOUNT_TYPES, nullable=True)
    _allowlist("distribution_course", DISTRIBUTION_COURSES,
               nullable=True)


def downgrade() -> None:
    _allowlist("account_type", ACCOUNT_TYPES, nullable=False)
    _allowlist("distribution_course", DISTRIBUTION_COURSES,
               nullable=False)
    op.execute(
        "ALTER TABLE investment_trusts"
        " ALTER COLUMN distribution_course SET DEFAULT "
        + chr(39) + DISTRIBUTION_COURSES[0] + chr(39))
    op.execute(
        "ALTER TABLE investment_trusts"
        " ALTER COLUMN monthly_distribution_yen SET DEFAULT 0")
    for column in _COLUMNS:
        op.execute(
            f"ALTER TABLE investment_trusts"
            f" ALTER COLUMN {column} SET NOT NULL")
