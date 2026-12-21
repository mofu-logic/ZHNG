"""判断の事実を銘柄側へ寄せる（Issue #624）。

メモ・希望購入価格・判断更新日は銘柄への判断の事実であり、
購入候補（candidates）は検討中という状態と優先度だけを持つ。
候補を削除しても判断の記録は消えず、再登録すると戻る。
保有の判断メモ（judgment_note）・判断日（judgment_on）とは
別々の事実として混ぜない。判断の事実が何も無い候補には
stock_judgments の行を作らない。既存の判断行の他の列は
上書きしない。

downgrade は3列を candidates へ戻し、候補行へ値を復元してから
stock_judgments 側の3列を落とす（候補でない銘柄の判断は
戻り先が無いため失われる）。
"""
from alembic import op

revision = "0040_candidate_judgment_to_stock"
down_revision = "0039_drop_dividend_benefits"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        "ALTER TABLE stock_judgments"
        " ADD COLUMN IF NOT EXISTS memo text,"
        " ADD COLUMN IF NOT EXISTS target_price numeric,"
        " ADD COLUMN IF NOT EXISTS judgment_updated_on date"
    )
    # 再適用（alembic_version を落として head を当て直す既存テストの
    # 流儀）でも壊れないよう、移行元列がある場合だけ移す。
    op.execute(
        "DO $$ BEGIN"
        " IF EXISTS (SELECT 1 FROM information_schema.columns"
        " WHERE table_name = 'candidates'"
        " AND column_name = 'memo') THEN"
        " INSERT INTO stock_judgments(code, memo, target_price,"
        " judgment_updated_on)"
        " SELECT code, memo, target_price, judgment_updated_on"
        " FROM candidates"
        " WHERE memo IS NOT NULL OR target_price IS NOT NULL"
        " OR judgment_updated_on IS NOT NULL"
        " ON CONFLICT(code) DO UPDATE SET"
        " memo = EXCLUDED.memo,"
        " target_price = EXCLUDED.target_price,"
        " judgment_updated_on = EXCLUDED.judgment_updated_on;"
        " END IF; END $$"
    )
    op.execute(
        "ALTER TABLE candidates"
        " DROP COLUMN IF EXISTS memo,"
        " DROP COLUMN IF EXISTS target_price,"
        " DROP COLUMN IF EXISTS judgment_updated_on"
    )


def downgrade() -> None:
    op.execute(
        "ALTER TABLE candidates"
        " ADD COLUMN IF NOT EXISTS memo text,"
        " ADD COLUMN IF NOT EXISTS target_price numeric,"
        " ADD COLUMN IF NOT EXISTS judgment_updated_on date"
    )
    op.execute(
        "DO $$ BEGIN"
        " IF EXISTS (SELECT 1 FROM information_schema.columns"
        " WHERE table_name = 'stock_judgments'"
        " AND column_name = 'memo') THEN"
        " UPDATE candidates c SET memo = j.memo,"
        " target_price = j.target_price,"
        " judgment_updated_on = j.judgment_updated_on"
        " FROM stock_judgments j WHERE j.code = c.code;"
        " END IF; END $$"
    )
    op.execute(
        "ALTER TABLE stock_judgments"
        " DROP COLUMN IF EXISTS memo,"
        " DROP COLUMN IF EXISTS target_price,"
        " DROP COLUMN IF EXISTS judgment_updated_on"
    )
