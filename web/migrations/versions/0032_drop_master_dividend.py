"""配当・優待マスタの配当列を削除する（Issue #577）。

配当予想の表示元は「最新開示の配当予想」（日次スナップショット
履歴の中で開示日が最も新しい配当予想）に一元化され、マスタ
（dividend_benefits）の配当列 dividend_forecast／dividend_auto／
dividend_disc_date は二重保存になるため削除する。マスタに残る
のは優待の手入力と、マスタ画面に出す銘柄の登録の役割。

削除前に、マスタ値がスナップショット側の最新開示より新しい
（またはスナップショット側に配当が無い）銘柄は、マスタ値を
最新スナップショット行へ移す。スナップショット行自体が無い
銘柄は開示日の行を作って移す（終値が無いため現在値には
影響しない）。これにより、マスタ登録のみでスナップショットへ
反映されてこなかった銘柄の配当も失われない。

downgrade は列だけを空で戻し、値は復元しない。
"""
from alembic import op

revision = "0032_drop_master_dividend"
down_revision = "0031_drop_buy_purchase_date"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # マスタ値（dividend_auto 優先、無ければ dividend_forecast）を、
    # スナップショット側に同じか新しい開示の配当が無い場合だけ移す。
    # stamp を戻して当て直す等、列が既に無い場合は移行済みとして
    # 何もしない（冪等）。
    op.execute(
        """
        DO $$
        BEGIN
          IF EXISTS (SELECT 1 FROM information_schema.columns
                     WHERE table_name = 'dividend_benefits'
                       AND column_name = 'dividend_forecast') THEN
        INSERT INTO daily_snapshots(code, snap_date, dividend_forecast,
                                    dividend_disc_date)
        SELECT d.code,
               COALESCE(
                   (SELECT MAX(s.snap_date) FROM daily_snapshots s
                    WHERE s.code = d.code),
                   d.dividend_disc_date,
                   CURRENT_DATE),
               COALESCE(d.dividend_auto, d.dividend_forecast),
               d.dividend_disc_date
        FROM dividend_benefits d
        WHERE COALESCE(d.dividend_auto, d.dividend_forecast) IS NOT NULL
          AND NOT EXISTS (
              SELECT 1 FROM daily_snapshots s
              WHERE s.code = d.code
                AND s.dividend_forecast IS NOT NULL
                AND (d.dividend_disc_date IS NULL
                     OR s.dividend_disc_date >= d.dividend_disc_date))
        ON CONFLICT (code, snap_date) DO UPDATE SET
            dividend_forecast = EXCLUDED.dividend_forecast,
            dividend_disc_date = EXCLUDED.dividend_disc_date;
          END IF;
        END $$;
        """
    )
    op.execute(
        "ALTER TABLE dividend_benefits"
        " DROP COLUMN IF EXISTS dividend_forecast,"
        " DROP COLUMN IF EXISTS dividend_auto,"
        " DROP COLUMN IF EXISTS dividend_disc_date"
    )


def downgrade() -> None:
    op.execute(
        "ALTER TABLE dividend_benefits"
        " ADD COLUMN IF NOT EXISTS dividend_forecast numeric,"
        " ADD COLUMN IF NOT EXISTS dividend_auto numeric,"
        " ADD COLUMN IF NOT EXISTS dividend_disc_date date"
    )
