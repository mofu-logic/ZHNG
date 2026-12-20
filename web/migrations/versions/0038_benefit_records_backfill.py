"""購入候補・保有銘柄分の優待レコードを補填する（Issue #605）。

購入候補＋保有銘柄（重複なし）分の benefits 行がある形にする。
今後は候補登録時と保有になったとき（保有の再導出）に初期値
「未設定」で行を作るので、ここでは既存の候補・保有で benefits
行が無い銘柄だけを「未設定」で補填する。既に benefits 行がある
銘柄は ON CONFLICT でそのままにし、状態・体感額などを上書き
しない。候補でも保有でもない銘柄は対象にしない。

downgrade は補填した行を消さない（元からあった行と区別が
つかず、消すと手入力した内容を失うため。0037 と同じ扱い）。
"""
from alembic import op

revision = "0038_benefit_records_backfill"
down_revision = "0037_benefit_master_backfill"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        "INSERT INTO benefits(code, benefit_status)"
        " SELECT code, '未設定' FROM ("
        " SELECT code FROM candidates"
        " UNION SELECT code FROM holdings"
        " ) AS targets"
        " ON CONFLICT(code) DO NOTHING"
    )


def downgrade() -> None:
    # 補填した行は元からあった行と区別できないため、何もしない。
    pass
