"""指標・配当の読み口 current_indicators VIEW を追加する（#577）。

相場表取り込みから夜間バッチの反映までの間、最新スナップ
ショット行には終値しか入らず、指標（PER・PBR・自己資本比率・
時価総額・ROE）と配当が空欄になる窓がある。表示は最新行では
なく、項目ごとに値のある直近行から読むことで窓を塞ぐ
（current_prices と同じ型の読み口。定義はこの VIEW に集約し、
画面・API・AI文脈はここだけを見る）。

- 指標は項目ごとに、値が入っている直近の行の値と根拠開示日を
  組で返す。価格依存指標（PER・PBR・時価総額）は表示時に
  再計算せず、直近の保存値をそのまま返す。
- 配当は最新開示の配当予想（開示日が最も新しい値。開示日
  未記録の行は行の日付を実効日として比べる）を返す。
- snap_date／prev_close は最新行のものを返す（前日終値代替や
  前日比の現行の意味を変えないため、項目ごとの直近にはしない）。

downgrade は VIEW を落とす。
"""
from alembic import op

revision = "0033_current_indicators_view"
down_revision = "0032_drop_master_dividend"
branch_labels = None
depends_on = None

_VIEW_SQL = """
CREATE OR REPLACE VIEW current_indicators AS
SELECT c.code,
       latest.snap_date,
       latest.prev_close,
       div.dividend_forecast,
       div.dividend_disc_date,
       div.dividend_yield,
       COALESCE(div.dividend_disc_date, div.snap_date)
           AS dividend_effective_date,
       per_row.per,
       pbr_row.pbr,
       pbr_row.pbr_disc_date,
       equity_row.equity_ratio,
       equity_row.equity_ratio_disc_date,
       cap_row.market_cap_m,
       cap_row.market_cap_disc_date,
       roe_row.roe,
       roe_row.roe_disc_date
FROM (SELECT DISTINCT code FROM daily_snapshots) c
LEFT JOIN LATERAL (
    SELECT snap_date, prev_close FROM daily_snapshots
    WHERE code = c.code ORDER BY snap_date DESC LIMIT 1
) latest ON true
LEFT JOIN LATERAL (
    SELECT dividend_forecast, dividend_disc_date, dividend_yield,
           snap_date
    FROM daily_snapshots
    WHERE code = c.code AND dividend_forecast IS NOT NULL
    ORDER BY COALESCE(dividend_disc_date, snap_date) DESC,
             dividend_disc_date DESC NULLS LAST, snap_date DESC
    LIMIT 1
) div ON true
LEFT JOIN LATERAL (
    SELECT per FROM daily_snapshots
    WHERE code = c.code AND per IS NOT NULL
    ORDER BY snap_date DESC LIMIT 1
) per_row ON true
LEFT JOIN LATERAL (
    SELECT pbr, pbr_disc_date FROM daily_snapshots
    WHERE code = c.code AND pbr IS NOT NULL
    ORDER BY snap_date DESC LIMIT 1
) pbr_row ON true
LEFT JOIN LATERAL (
    SELECT equity_ratio, equity_ratio_disc_date FROM daily_snapshots
    WHERE code = c.code AND equity_ratio IS NOT NULL
    ORDER BY snap_date DESC LIMIT 1
) equity_row ON true
LEFT JOIN LATERAL (
    SELECT market_cap_m, market_cap_disc_date FROM daily_snapshots
    WHERE code = c.code AND market_cap_m IS NOT NULL
    ORDER BY snap_date DESC LIMIT 1
) cap_row ON true
LEFT JOIN LATERAL (
    SELECT roe, roe_disc_date FROM daily_snapshots
    WHERE code = c.code AND roe IS NOT NULL
    ORDER BY snap_date DESC LIMIT 1
) roe_row ON true
"""


def upgrade() -> None:
    op.execute(_VIEW_SQL)


def downgrade() -> None:
    op.execute("DROP VIEW IF EXISTS current_indicators")
