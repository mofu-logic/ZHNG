"""price_points テーブルを廃止し、現在値 VIEW に置き換える。

現在値の正は daily_snapshots（株式相場表の終値）に一本化する。
current_prices VIEW は銘柄ごとに、終値が入っている直近の
snap_date の終値を price、その日の15:30 JST を captured_at
として返す。直近行の終値が NULL の銘柄は、それより前の終値を
現在値とし、取得日時もその終値の日に合わせる。終値が一度も
無い銘柄は行を持たない。day_high / day_low / volume は
daily_snapshots 側が正のため VIEW には持ち込まない。

downgrade は VIEW を落として price_points テーブル（旧形状）を
作り直すが、廃止時に落とした行の値は戻らない。
"""
from alembic import op

revision = "0028_current_prices_view"
down_revision = "0027_quotation_master"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("DROP TABLE IF EXISTS price_points")
    op.execute(
        "CREATE OR REPLACE VIEW current_prices AS"
        " SELECT DISTINCT ON (code) code,"
        "        close_price AS price,"
        "        ((snap_date + time '15:30')"
        "         AT TIME ZONE 'Asia/Tokyo') AS captured_at"
        " FROM daily_snapshots"
        " WHERE close_price IS NOT NULL"
        " ORDER BY code, snap_date DESC"
    )


def downgrade() -> None:
    # 旧形状のテーブルだけ作り直す。値は戻らない。
    op.execute("DROP VIEW IF EXISTS current_prices")
    op.execute(
        "CREATE TABLE IF NOT EXISTS price_points("
        " id serial PRIMARY KEY, code text NOT NULL,"
        " captured_at timestamptz NOT NULL,"
        " price numeric NOT NULL, day_high numeric, day_low numeric,"
        " volume bigint)"
    )
