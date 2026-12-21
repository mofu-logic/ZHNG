"""優待「あり」だがマスタ行が無い銘柄を補填する（Issue #583）。

配当・優待マスタ画面は dividend_benefits を主表にするため、
benefits だけに「あり」と書かれた銘柄は画面に出ず、体感額・
内容を編集できなかった。今後は優待状態を「あり」に書く中央の
入口でマスタ行も作る（メンバー規則）ので、ここでは既存の
「あり」でマスタ行が無い銘柄だけを補填する。「なし」「未設定」
「廃止」の銘柄は対象にしない。既にマスタ行がある銘柄は
ON CONFLICT でそのままにする。

downgrade は補填した行を消さない（元からあった行と区別が
つかず、消すと編集できる状態を失うため）。
"""
from alembic import op

revision = "0037_benefit_master_backfill"
down_revision = "0036_policy_unify"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # dividend_benefits は 0039 で廃止されるため、stamp を戻して
    # 当て直す場合はテーブルが無いことがある（冪等）。
    op.execute(
        "DO $$ BEGIN"
        " IF EXISTS (SELECT 1 FROM information_schema.tables"
        " WHERE table_name = 'dividend_benefits') THEN"
        " INSERT INTO dividend_benefits(code)"
        " SELECT code FROM benefits WHERE benefit_status = 'あり'"
        " ON CONFLICT(code) DO NOTHING;"
        " END IF; END $$"
    )


def downgrade() -> None:
    # 補填した行は元からあった行と区別できないため、何もしない。
    pass
