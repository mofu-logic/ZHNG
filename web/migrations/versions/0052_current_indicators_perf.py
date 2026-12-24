"""current_indicators の評価を速くする（#717）。

daily_snapshots は全銘柄分を日次で蓄積するため行数が多く、
指標・配当の値がある行は各項目とも全体の0.4%未満しかない。
項目ごとに値のある行だけの部分インデックス
（(code, snap_date DESC)、値は INCLUDE）を張り、VIEW の
「項目ごとに値のある直近行」の取得が銘柄の全行走査にならない
ようにする（現在値の部分インデックス 0029 と同じ形）。

あわせて配当の選択を単純化する。従来は開示日未記録の行ごとに
「最新開示と同値か」の副問い合わせが走っていた。最新開示の
値の集合を銘柄ごとに1回だけ求める LATERAL に切り出し、
未記録行はその集合への所属で外す。選ばれる行は変わらない：
従来の EXISTS（開示日が最大の行に同値がある）と、最大開示日の
値の集合への所属は同じ条件で、開示日付き行が無い銘柄では
集合が空になり未記録行は外れない。

downgrade は 0034 の VIEW 定義に戻し、インデックスを落とす。
"""
from alembic import op

revision = "0052_current_indicators_perf"
down_revision = "0051_ai_screening_templates"
branch_labels = None
depends_on = None

# (インデックス名, 項目列, INCLUDE 列)
_INDEXES = (
    ("daily_snapshots_dividend_idx", "dividend_forecast",
     "dividend_forecast, dividend_disc_date, dividend_yield"),
    ("daily_snapshots_per_idx", "per", "per"),
    ("daily_snapshots_pbr_idx", "pbr", "pbr, pbr_disc_date"),
    ("daily_snapshots_equity_ratio_idx", "equity_ratio",
     "equity_ratio, equity_ratio_disc_date"),
    ("daily_snapshots_market_cap_idx", "market_cap_m",
     "market_cap_m, market_cap_disc_date"),
    ("daily_snapshots_roe_idx", "roe", "roe, roe_disc_date"),
)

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


def upgrade() -> None:
    for name, item, include in _INDEXES:
        op.execute(
            f"CREATE INDEX IF NOT EXISTS {name}"
            " ON daily_snapshots (code, snap_date DESC)"
            f" INCLUDE ({include})"
            f" WHERE {item} IS NOT NULL"
        )
    op.execute(_VIEW_SQL)


def downgrade() -> None:
    op.execute(_PREVIOUS_VIEW_SQL)
    for name, _item, _include in _INDEXES:
        op.execute(f"DROP INDEX IF EXISTS {name}")
