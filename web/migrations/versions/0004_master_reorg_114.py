"""配当・優待マスタの再編（Issue #114 PR1）。

判断データ（judgment_on／judgment_note／policy／funding_target）を
dividend_benefits から新テーブル stock_judgments へ移し、マスタから
判断列と優待列（benefit_value／benefit_desc）を落とす。優待の金額・
内容と benefit_memos の全行は新テーブル benefits へ統合し、
benefit_memos を廃止する。benefits.benefit_status の初期値は、金額
が 0 より大きいか内容が空でない行を「あり」、それ以外を「未設定」
とする（メモのみの銘柄も「未設定」）。
"""
from alembic import op

revision = "0004_master_reorg_114"
down_revision = "0003_remove_monthly_target"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        "CREATE TABLE IF NOT EXISTS stock_judgments("
        " code text PRIMARY KEY, judgment_on date, judgment_note text,"
        " policy text, funding_target boolean)"
    )
    # 再適用（alembic_version を落として head を当て直す既存テストの
    # 流儀）でも壊れないよう、移行元列がある場合だけ移す。
    op.execute(
        "DO $$ BEGIN"
        " IF EXISTS (SELECT 1 FROM information_schema.columns"
        " WHERE table_name = 'dividend_benefits'"
        " AND column_name = 'judgment_on') THEN"
        " INSERT INTO stock_judgments(code, judgment_on, judgment_note,"
        " policy, funding_target)"
        " SELECT code, judgment_on, judgment_note, policy, funding_target"
        " FROM dividend_benefits"
        " WHERE judgment_on IS NOT NULL OR judgment_note IS NOT NULL"
        " OR policy IS NOT NULL OR funding_target IS NOT NULL"
        " ON CONFLICT(code) DO NOTHING;"
        " END IF; END $$"
    )
    op.execute(
        "CREATE TABLE IF NOT EXISTS benefits("
        " code text PRIMARY KEY,"
        " benefit_status text NOT NULL DEFAULT '未設定',"
        " benefit_value numeric, benefit_desc text,"
        " shareholder_no text, deadline_1 date, deadline_2 date,"
        " delivery_waiting boolean NOT NULL DEFAULT FALSE,"
        " handling_status text,"
        " form_arrival_1 date, form_arrival_2 date,"
        " item_arrival_1 date, item_arrival_2 date)"
    )
    op.execute(
        "DO $$ BEGIN"
        " IF EXISTS (SELECT 1 FROM information_schema.columns"
        " WHERE table_name = 'dividend_benefits'"
        " AND column_name = 'benefit_value') THEN"
        " INSERT INTO benefits(code, benefit_status, benefit_value,"
        " benefit_desc)"
        " SELECT code,"
        " CASE WHEN COALESCE(benefit_value, 0) > 0"
        " OR COALESCE(benefit_desc, '') <> ''"
        " THEN 'あり' ELSE '未設定' END,"
        " benefit_value, benefit_desc FROM dividend_benefits"
        " ON CONFLICT(code) DO NOTHING;"
        " END IF; END $$"
    )
    # 再適用時、benefits が単一レコード化（0041）後の形状だと
    # 旧2回分スロットが無いため、移行元として足し戻す
    # （0041 が再び移して落とす）。
    op.execute(
        "ALTER TABLE benefits"
        " ADD COLUMN IF NOT EXISTS shareholder_no text,"
        " ADD COLUMN IF NOT EXISTS deadline_1 date,"
        " ADD COLUMN IF NOT EXISTS deadline_2 date,"
        " ADD COLUMN IF NOT EXISTS delivery_waiting"
        " boolean NOT NULL DEFAULT FALSE,"
        " ADD COLUMN IF NOT EXISTS handling_status text,"
        " ADD COLUMN IF NOT EXISTS form_arrival_1 date,"
        " ADD COLUMN IF NOT EXISTS form_arrival_2 date,"
        " ADD COLUMN IF NOT EXISTS item_arrival_1 date,"
        " ADD COLUMN IF NOT EXISTS item_arrival_2 date"
    )
    op.execute(
        "DO $$ BEGIN"
        " IF EXISTS (SELECT 1 FROM information_schema.tables"
        " WHERE table_name = 'benefit_memos') THEN"
        " INSERT INTO benefits(code, benefit_status, shareholder_no,"
        " deadline_1, deadline_2, delivery_waiting, handling_status,"
        " form_arrival_1, form_arrival_2, item_arrival_1, item_arrival_2)"
        " SELECT code, '未設定', shareholder_no, deadline_1, deadline_2,"
        " delivery_waiting, status, form_arrival_1, form_arrival_2,"
        " item_arrival_1, item_arrival_2 FROM benefit_memos"
        " ON CONFLICT(code) DO UPDATE SET"
        " shareholder_no = EXCLUDED.shareholder_no,"
        " deadline_1 = EXCLUDED.deadline_1,"
        " deadline_2 = EXCLUDED.deadline_2,"
        " delivery_waiting = EXCLUDED.delivery_waiting,"
        " handling_status = EXCLUDED.handling_status,"
        " form_arrival_1 = EXCLUDED.form_arrival_1,"
        " form_arrival_2 = EXCLUDED.form_arrival_2,"
        " item_arrival_1 = EXCLUDED.item_arrival_1,"
        " item_arrival_2 = EXCLUDED.item_arrival_2;"
        " END IF; END $$"
    )
    op.execute("DROP TABLE IF EXISTS benefit_memos")
    for col in ("benefit_value", "benefit_desc", "judgment_on",
                "judgment_note", "policy", "funding_target"):
        # dividend_benefits は 0039 で廃止されるため、stamp を
        # 戻して当て直す場合はテーブルが無いことがある（冪等）。
        op.execute(
            "DO $$ BEGIN"
            " IF EXISTS (SELECT 1 FROM information_schema.tables"
            " WHERE table_name = 'dividend_benefits') THEN"
            f" ALTER TABLE dividend_benefits"
            f" DROP COLUMN IF EXISTS {col};"
            " END IF; END $$"
        )


def downgrade() -> None:
    raise NotImplementedError(
        "0004 の downgrade は用意しない"
        "（スキーマの巻き戻しはバックアップからの復元で行う）"
    )
