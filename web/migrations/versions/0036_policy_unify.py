"""方針を銘柄に対して1つに一元化する（Issue #582）。

方針の正は stock_judgments.policy の1つだけとし、購入候補
（candidates.policy）と買い履歴（buy_lots.policy）の複写を落とす。
移行の優先順位は保有の判断、無ければ候補、無ければ買い履歴の
最新（約定日、無ければ注文日、最後は id の新しい順。方針が空の
行は対象にしない）。判断の行があっても方針が空なら下位の値で
埋め、判断の行が無ければ作る。方針がどこにも無い銘柄には
判断の行を作らない。

downgrade は落とした2列を戻す（値は復元しない）。
"""
from alembic import op

revision = "0036_policy_unify"
down_revision = "0035_benefit_record_months"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # 再適用（alembic_version を落として head を当て直す既存テストの
    # 流儀）でも壊れないよう、移行元列がある場合だけ移す。
    op.execute(
        "DO $$ BEGIN"
        " IF EXISTS (SELECT 1 FROM information_schema.columns"
        " WHERE table_name = 'candidates'"
        " AND column_name = 'policy') THEN"
        " INSERT INTO stock_judgments(code, policy)"
        " SELECT code, policy FROM candidates"
        " WHERE COALESCE(policy, '') <> ''"
        " ON CONFLICT(code) DO UPDATE SET policy = EXCLUDED.policy"
        " WHERE COALESCE(stock_judgments.policy, '') = '';"
        " END IF; END $$"
    )
    op.execute(
        "DO $$ BEGIN"
        " IF EXISTS (SELECT 1 FROM information_schema.columns"
        " WHERE table_name = 'buy_lots'"
        " AND column_name = 'policy') THEN"
        " INSERT INTO stock_judgments(code, policy)"
        " SELECT DISTINCT ON (code) code, policy FROM buy_lots"
        " WHERE code IS NOT NULL AND COALESCE(policy, '') <> ''"
        " ORDER BY code,"
        " COALESCE(executed_date, order_start_date) DESC NULLS LAST,"
        " id DESC"
        " ON CONFLICT(code) DO UPDATE SET policy = EXCLUDED.policy"
        " WHERE COALESCE(stock_judgments.policy, '') = '';"
        " END IF; END $$"
    )
    op.execute("ALTER TABLE candidates DROP COLUMN IF EXISTS policy")
    op.execute("ALTER TABLE buy_lots DROP COLUMN IF EXISTS policy")


def downgrade() -> None:
    op.execute(
        "ALTER TABLE candidates ADD COLUMN IF NOT EXISTS policy text")
    op.execute(
        "ALTER TABLE buy_lots ADD COLUMN IF NOT EXISTS policy text")
