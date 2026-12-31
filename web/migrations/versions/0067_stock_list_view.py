"""保有・購入候補の共通読み口 stock_list_view と優待更新日（#956）。

配当・優待マスタ画面を削除し、保有銘柄一覧と購入候補のデータ
取り出しを銘柄ごとに1行の VIEW に寄せる。母集団は保有∪購入候補
∪優待レコードで、優待だけの銘柄も VIEW には居るが、両画面は
is_holding / is_candidate で絞るため一覧には出ない（入口を残さ
ない割り切り）。テーブルは現行維持で、追加するのは優待の事実が
最後に変わった日 benefit_updated_on だけ。既存行は空から始め、
登録日 created_on はデータだけ残して VIEW には出さない。

現在値・指標は VIEW に入れない。読み口 current_prices /
current_indicators への結合は画面側で LATERAL＋OFFSET 0 の形を
保ち、銘柄ごとに引く速度前提を崩さないためである。

downgrade は VIEW と benefit_updated_on を落とす。
"""
from alembic import op

revision = "0067_stock_list_view"
down_revision = "0066_per_disc_date"
branch_labels = None
depends_on = None

_VIEW_SQL = """
CREATE OR REPLACE VIEW stock_list_view AS
SELECT codes.code,
       s.name,
       s.market,
       s.industry,
       COALESCE(b.benefit_status, '未設定') AS benefit_status,
       b.benefit_value,
       b.benefit_desc,
       COALESCE(b.benefit_record_months, '{}'::integer[])
           AS benefit_record_months,
       b.benefit_official_url,
       b.benefit_updated_on,
       j.policy,
       j.judgment_on,
       j.judgment_note,
       j.funding_target,
       j.memo,
       j.target_price,
       j.judgment_updated_on,
       EXISTS (SELECT 1 FROM holdings h WHERE h.code = codes.code)
           AS is_holding,
       tot.total_shares,
       c.code IS NOT NULL AS is_candidate,
       c.added_at AS candidate_added_at,
       c.priority AS candidate_priority
FROM (
    SELECT code FROM holdings
    UNION
    SELECT code FROM candidates
    UNION
    SELECT code FROM benefits
) codes
LEFT JOIN stocks s ON s.code = codes.code
LEFT JOIN benefits b ON b.code = codes.code
LEFT JOIN stock_judgments j ON j.code = codes.code
LEFT JOIN candidates c ON c.code = codes.code
LEFT JOIN (
    SELECT code, SUM(shares) AS total_shares
    FROM holdings GROUP BY code
) tot ON tot.code = codes.code
"""


def upgrade() -> None:
    op.execute(
        "ALTER TABLE benefits"
        " ADD COLUMN IF NOT EXISTS benefit_updated_on date")
    # stamp を戻して再適用する経路では、0068 で is_holding を
    # 落とした後の VIEW が残っている。列の増える CREATE OR
    # REPLACE は列名の付け替えとして失敗するため、先に落とす
    # （Issue #962）。
    op.execute("DROP VIEW IF EXISTS stock_list_view")
    op.execute(_VIEW_SQL)


def downgrade() -> None:
    op.execute("DROP VIEW IF EXISTS stock_list_view")
    op.execute(
        "ALTER TABLE benefits DROP COLUMN IF EXISTS benefit_updated_on")
