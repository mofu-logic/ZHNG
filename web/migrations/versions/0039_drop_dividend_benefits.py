"""dividend_benefits テーブルを廃止する（Issue #614）。

配当・優待マスタ画面の一覧は benefits から優待「あり」で絞って
引く形にし、マスタ登録だけを担っていた dividend_benefits を
落とす。登録日（created_on）は見え方を変えないため benefits 側
へ移して保持する。マスタ行だけあって benefits 行が無い銘柄は、
登録日を失わないよう「未設定」の benefits 行を作って引き継ぐ
（一覧には「あり」でないため出ない）。created_on に既定値は
付けない。マスタ行が無かった既存 benefits 行に移行日が入ると、
後日「あり」になったとき登録日が前倒しで固定されてしまうため、
その銘柄の登録日は空のままにし、「あり」になったときに
アプリ側でその日を入れる。

downgrade は dividend_benefits を作り直し、benefits の登録日を
戻して benefits.created_on を落とす。優待「あり」でない銘柄の
マスタ行も戻る点は、廃止前の母集団と完全には一致しない。
"""
from alembic import op

revision = "0039_drop_dividend_benefits"
down_revision = "0038_benefit_records_backfill"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        "ALTER TABLE benefits"
        " ADD COLUMN IF NOT EXISTS created_on date"
    )
    # 再適用時に既定値付きの列が残っていても外す（既定値があると
    # 「なし」「未設定」の行にも登録日が入ってしまう）。
    op.execute(
        "ALTER TABLE benefits"
        " ALTER COLUMN created_on DROP DEFAULT"
    )
    # 再適用（alembic_version を落として head を当て直す既存テストの
    # 流儀）でも壊れないよう、移行元テーブルがある場合だけ移す。
    op.execute(
        "DO $$ BEGIN"
        " IF EXISTS (SELECT 1 FROM information_schema.tables"
        " WHERE table_name = 'dividend_benefits') THEN"
        " INSERT INTO benefits(code, benefit_status, created_on)"
        " SELECT code, '未設定', created_on FROM dividend_benefits"
        " ON CONFLICT(code) DO UPDATE SET"
        " created_on = COALESCE(EXCLUDED.created_on,"
        " benefits.created_on);"
        " END IF; END $$"
    )
    op.execute("DROP TABLE IF EXISTS dividend_benefits")


def downgrade() -> None:
    op.execute(
        "CREATE TABLE IF NOT EXISTS dividend_benefits("
        " code text PRIMARY KEY,"
        " created_on date DEFAULT CURRENT_DATE)"
    )
    op.execute(
        "INSERT INTO dividend_benefits(code, created_on)"
        " SELECT code, created_on FROM benefits"
        " ON CONFLICT(code) DO NOTHING"
    )
    op.execute(
        "ALTER TABLE benefits DROP COLUMN IF EXISTS created_on")
