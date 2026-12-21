"""配当・優待マスタの配当列を削除する（Issue #577）。

配当予想の表示元は「最新開示の配当予想」（日次スナップショット
履歴の中で開示日が最も新しい配当予想。開示日未記録の行は行の
日付時点で表示されていた値として扱う、core.dividend_forecast）
に一元化され、マスタ（dividend_benefits）の配当列
dividend_forecast／dividend_auto／dividend_disc_date は二重保存に
なるため削除する。マスタに残るのは優待の手入力と、マスタ画面に
出す銘柄の登録の役割。

削除前にマスタ値を日次スナップショットへ移し、値を失わない。
移し方は次のとおりで、既存のスナップショット行は書き換えない
（履歴の旧配当・利回り・PERを消さない）。

- 開示日があるマスタ値: スナップショット側に同じか新しい開示の
  配当が無い場合だけ、開示日の行として別に移す。開示日の行が
  既にある場合は、その行を書き換えず空いている直前の日付の行に
  移す（入口は開示日で選ぶため行の日付は表示に影響しない）。
- 開示日が未記録のマスタ値: 移行前はこの値が銘柄詳細・AI文脈に
  出ていたため、入口の現在値と異なる場合は失わずに移し、表示も
  保つ。直近スナップショット日付から遡って空いている日付の行に
  開示日未記録のまま移すため、入口では行の日付を実効日として
  既存の開示日付き値より優先される。入口の現在値と同値の場合は
  開示日表示を消さないよう移行行を作らない。
- スナップショット行自体が無い銘柄は、開示日（未記録なら全体の
  直近スナップショット日付）の行を作って移す。終値が無いため
  現在値には影響しない。
- 移行行の配当利回りは直近終値で計算して入れる（データ更新
  画面で新しい配当と古い利回りが並ばないため）。PERは配当から
  導けないため移行行には入れない。

downgrade は列だけを空で戻し、値は復元しない。
"""
from alembic import op

revision = "0032_drop_master_dividend"
down_revision = "0031_drop_buy_purchase_date"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # マスタ値（dividend_auto 優先、無ければ dividend_forecast）を
    # 別行として移す。stamp を戻して当て直す等、列が既に無い場合は
    # 移行済みとして何もしない（冪等）。
    op.execute(
        """
        DO $$
        BEGIN
          IF EXISTS (SELECT 1 FROM information_schema.columns
                     WHERE table_name = 'dividend_benefits'
                       AND column_name = 'dividend_forecast') THEN
        INSERT INTO daily_snapshots(code, snap_date, dividend_forecast,
                                    dividend_disc_date, dividend_yield)
        SELECT m.code, cand.snap_date, m.value, m.disc_date,
               CASE WHEN lc.close_price > 0
                    THEN m.value / lc.close_price * 100 END
        FROM (
            SELECT d.code,
                   COALESCE(d.dividend_auto, d.dividend_forecast)
                       AS value,
                   d.dividend_disc_date AS disc_date,
                   (SELECT MAX(s.snap_date) FROM daily_snapshots s
                    WHERE s.code = d.code) AS latest_snap
            FROM dividend_benefits d
            WHERE COALESCE(d.dividend_auto, d.dividend_forecast)
                      IS NOT NULL
              AND (
                -- 開示日あり: 同じか新しい開示がスナップショットに
                -- 無い場合だけ移す
                (d.dividend_disc_date IS NOT NULL AND NOT EXISTS (
                    SELECT 1 FROM daily_snapshots s
                    WHERE s.code = d.code
                      AND s.dividend_forecast IS NOT NULL
                      AND s.dividend_disc_date >= d.dividend_disc_date))
                -- 開示日未記録: 入口の現在値と異なる場合だけ移す
                -- （同値なら開示日付きの既存行の表示を保つ）
                OR (d.dividend_disc_date IS NULL AND NOT EXISTS (
                    SELECT 1 FROM (
                        SELECT s.dividend_forecast
                        FROM daily_snapshots s
                        WHERE s.code = d.code
                          AND s.dividend_forecast IS NOT NULL
                        ORDER BY COALESCE(s.dividend_disc_date,
                                          s.snap_date) DESC,
                                 s.dividend_disc_date DESC NULLS LAST,
                                 s.snap_date DESC
                        LIMIT 1) w
                    WHERE w.dividend_forecast =
                          COALESCE(d.dividend_auto,
                                   d.dividend_forecast)))
              )
        ) m
        LEFT JOIN LATERAL (
            SELECT s.close_price FROM daily_snapshots s
            WHERE s.code = m.code AND s.close_price IS NOT NULL
            ORDER BY s.snap_date DESC LIMIT 1
        ) lc ON true
        JOIN LATERAL (
            -- 移行行の日付: 開示日（直近行より後にはしない）または
            -- 直近行の日付を起点に、空いている日付まで遡る。
            -- 既存行は書き換えず、移行行が最新行にもならない。
            -- 366日遡っても空きが無い場合は最古行の前日に置く。
            SELECT COALESCE(
                (SELECT base.base_date - g
                 FROM (SELECT CASE
                           WHEN m.disc_date IS NOT NULL
                           THEN LEAST(m.disc_date,
                                      COALESCE(m.latest_snap,
                                               m.disc_date))
                           ELSE COALESCE(m.latest_snap,
                                (SELECT MAX(snap_date)
                                 FROM daily_snapshots),
                                CURRENT_DATE)
                         END AS base_date) base,
                      generate_series(0, 366) g
                 WHERE NOT EXISTS (
                     SELECT 1 FROM daily_snapshots s
                     WHERE s.code = m.code
                       AND s.snap_date = base.base_date - g)
                 ORDER BY g LIMIT 1),
                (SELECT MIN(s.snap_date) - 1 FROM daily_snapshots s
                 WHERE s.code = m.code)
            ) AS snap_date
        ) cand ON cand.snap_date IS NOT NULL
        ON CONFLICT (code, snap_date) DO NOTHING;
          END IF;
        END $$;
        """
    )
    # dividend_benefits は 0039 で廃止されるため、stamp を戻して
    # 当て直す場合はテーブルが無いことがある（冪等）。
    op.execute(
        "DO $$ BEGIN"
        " IF EXISTS (SELECT 1 FROM information_schema.tables"
        " WHERE table_name = 'dividend_benefits') THEN"
        " ALTER TABLE dividend_benefits"
        " DROP COLUMN IF EXISTS dividend_forecast,"
        " DROP COLUMN IF EXISTS dividend_auto,"
        " DROP COLUMN IF EXISTS dividend_disc_date;"
        " END IF; END $$"
    )


def downgrade() -> None:
    op.execute(
        "DO $$ BEGIN"
        " IF EXISTS (SELECT 1 FROM information_schema.tables"
        " WHERE table_name = 'dividend_benefits') THEN"
        " ALTER TABLE dividend_benefits"
        " ADD COLUMN IF NOT EXISTS dividend_forecast numeric,"
        " ADD COLUMN IF NOT EXISTS dividend_auto numeric,"
        " ADD COLUMN IF NOT EXISTS dividend_disc_date date;"
        " END IF; END $$"
    )
