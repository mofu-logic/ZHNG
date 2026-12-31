"""stock_list_view.is_holding を落とす（Issue #962、#959 判断3）。

is_holding は本番コード未使用で参照はテストのみだった。保有銘柄
一覧は holdings との結合で、購入候補は is_candidate で絞って
おり、優待だけの銘柄はどちらの一覧にも出ない。マイグレーション
0067 の説明文「両画面は is_holding / is_candidate で絞る」は
実態とずれていたため、ここで列を落として実態に合わせる。保有か
どうかは保有合計株数 total_shares（保有が無ければ NULL）で分かる。

列を減らす CREATE OR REPLACE VIEW は PostgreSQL でできないため、
VIEW を落として作り直す（stock_list_view に依存する VIEW は無い）。
母集団（保有∪購入候補∪優待レコード）と他の列は変えないため、
一覧クエリの LATERAL＋OFFSET 0 の形と速度前提は崩れない。

downgrade は 0067 の定義（is_holding あり）に戻す。
"""
from alembic import op

revision = "0068_drop_is_holding"
down_revision = "0067_stock_list_view"
branch_labels = None
depends_on = None

_VIEW_BODY = """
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

_VIEW_SQL = "CREATE VIEW stock_list_view AS" + _VIEW_BODY

_PREVIOUS_VIEW_SQL = """
CREATE VIEW stock_list_view AS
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
    op.execute("DROP VIEW IF EXISTS stock_list_view")
    op.execute(_VIEW_SQL)


def downgrade() -> None:
    op.execute("DROP VIEW IF EXISTS stock_list_view")
    op.execute(_PREVIOUS_VIEW_SQL)
