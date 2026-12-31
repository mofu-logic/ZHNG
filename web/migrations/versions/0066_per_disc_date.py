"""PERの根拠開示日（per_disc_date）を保持する（Issue #948）。

従来PERは配当予想があるときだけ配当予想の開示日と一緒に更新
され、最新予想で計算できない場合も古い値が読み口に残っていた。
予想EPSの開示日を別列に保持し、読み口 current_indicators は
PERまたはその開示日のある直近行の値を返す（計算できない最新
予想では per がNULLの行が選ばれ、古い値を出さない）。相場表
取り込み直後の行（どちらもNULL）は従来どおり読み飛ばす。

downgrade は列とインデックスを落とし、0052 のVIEW定義に戻す。
"""
from alembic import op

revision = "0066_per_disc_date"
down_revision = "0065_csv_import_presets"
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
       roe_row.roe_disc_date,
       per_row.per_disc_date
FROM (SELECT DISTINCT code FROM daily_snapshots) c
LEFT JOIN LATERAL (
    SELECT snap_date, prev_close FROM daily_snapshots
    WHERE code = c.code ORDER BY snap_date DESC LIMIT 1
) latest ON true
LEFT JOIN LATERAL (
    SELECT ARRAY(
        SELECT DISTINCT v.dividend_forecast
        FROM daily_snapshots v
        WHERE v.code = c.code
          AND v.dividend_forecast IS NOT NULL
          AND v.dividend_disc_date = (
              SELECT MAX(m.dividend_disc_date)
              FROM daily_snapshots m
              WHERE m.code = c.code
                AND m.dividend_forecast IS NOT NULL
          )
    ) AS latest_values
) latest_div ON true
LEFT JOIN LATERAL (
    SELECT d.dividend_forecast, d.dividend_disc_date,
           d.dividend_yield, d.snap_date
    FROM daily_snapshots d
    WHERE d.code = c.code AND d.dividend_forecast IS NOT NULL
      AND NOT (
          d.dividend_disc_date IS NULL
          AND d.dividend_forecast = ANY(latest_div.latest_values)
      )
    ORDER BY COALESCE(d.dividend_disc_date, d.snap_date) DESC,
             d.dividend_disc_date DESC NULLS LAST, d.snap_date DESC
    LIMIT 1
) div ON true
LEFT JOIN LATERAL (
    SELECT per, per_disc_date FROM daily_snapshots
    WHERE code = c.code
      AND (per IS NOT NULL OR per_disc_date IS NOT NULL)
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
    SELECT ARRAY(
        SELECT DISTINCT v.dividend_forecast
        FROM daily_snapshots v
        WHERE v.code = c.code
          AND v.dividend_forecast IS NOT NULL
          AND v.dividend_disc_date = (
              SELECT MAX(m.dividend_disc_date)
              FROM daily_snapshots m
              WHERE m.code = c.code
                AND m.dividend_forecast IS NOT NULL
          )
    ) AS latest_values
) latest_div ON true
LEFT JOIN LATERAL (
    SELECT d.dividend_forecast, d.dividend_disc_date,
           d.dividend_yield, d.snap_date
    FROM daily_snapshots d
    WHERE d.code = c.code AND d.dividend_forecast IS NOT NULL
      AND NOT (
          d.dividend_disc_date IS NULL
          AND d.dividend_forecast = ANY(latest_div.latest_values)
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


def upgrade() -> None:
    op.execute(
        "ALTER TABLE daily_snapshots"
        " ADD COLUMN IF NOT EXISTS per_disc_date date")
    op.execute(
        "CREATE INDEX IF NOT EXISTS daily_snapshots_per_disc_idx"
        " ON daily_snapshots (code, snap_date DESC)"
        " INCLUDE (per, per_disc_date)"
        " WHERE per IS NOT NULL OR per_disc_date IS NOT NULL")
    op.execute(_VIEW_SQL)


def downgrade() -> None:
    # 列を減らすため CREATE OR REPLACE では置き換えられない。
    op.execute("DROP VIEW IF EXISTS current_indicators")
    op.execute(_PREVIOUS_VIEW_SQL.replace(
        "CREATE OR REPLACE VIEW", "CREATE VIEW", 1))
    op.execute("DROP INDEX IF EXISTS daily_snapshots_per_disc_idx")
    op.execute(
        "ALTER TABLE daily_snapshots DROP COLUMN IF EXISTS per_disc_date")
