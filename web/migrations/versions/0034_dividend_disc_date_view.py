"""current_indicators の配当選択で同値の開示日NULL行に開示日を消させない。

開示日付き行と同値の開示日未記録行が前後に並ぶと、未記録行の
実効日（行の日付）が開示日より新しいため未記録行が選ばれ、
値が同じでも開示日表示が「―」になっていた（Issue #577 の
実例確認で発見）。最新開示の値と同値の開示日未記録行は競合
から外し、開示日付き行を選ぶ。値が異なる開示日未記録行
（移行したマスタ値など）は従来どおり行の日付を実効日として
競い、表示を保つ。定義は引き続きこの VIEW に集約する
（ADR 029）。

downgrade は 0033 の VIEW 定義に戻す。
"""
from alembic import op

revision = "0034_dividend_disc_date_view"
down_revision = "0033_current_indicators_view"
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
    SELECT d.dividend_forecast, d.dividend_disc_date,
           d.dividend_yield, d.snap_date
    FROM daily_snapshots d
    WHERE d.code = c.code AND d.dividend_forecast IS NOT NULL
      AND NOT (
          d.dividend_disc_date IS NULL
          AND EXISTS (
              SELECT 1 FROM daily_snapshots latest_disc
              WHERE latest_disc.code = d.code
                AND latest_disc.dividend_forecast
                    = d.dividend_forecast
                AND latest_disc.dividend_disc_date = (
                    SELECT MAX(m.dividend_disc_date)
                    FROM daily_snapshots m
                    WHERE m.code = d.code
                      AND m.dividend_forecast IS NOT NULL
                )
          )
      )
    ORDER BY COALESCE(d.dividend_disc_date, d.snap_date) DESC,
             d.dividend_disc_date DESC NULLS LAST, d.snap_date DESC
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

_PREVIOUS_VIEW_SQL = """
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
    op.execute(_PREVIOUS_VIEW_SQL)
