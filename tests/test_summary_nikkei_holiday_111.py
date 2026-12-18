"""取引日判定 is_trading_day の単体テスト（Issue #111 由来）。

サマリー画面の日経平均の休場日注記は、日経平均の表示・取得の
削除（Issue #502）で無くなった。取引日判定は株式相場表の
取り込み等で使うため、app.trading_calendar の公開関数
is_trading_day(conn, d)（保持済み祝日データを読み、その日が
取引日なら True を返す）の検証だけを残す。
"""
from datetime import date

from app import trading_calendar


# --- is_trading_day の単体テスト ---


def test_is_trading_day_weekday(db):
    # 2026-12-04（金）は通常の取引日。
    assert trading_calendar.is_trading_day(db, date(2026, 12, 4)) is True


def test_is_trading_day_saturday(db):
    # 2026-12-05 は土曜日。
    assert trading_calendar.is_trading_day(db, date(2026, 12, 5)) is False


def test_is_trading_day_holiday_weekday(db):
    # 平日でも trading_holidays に入っていれば休場日。
    db.execute(
        "INSERT INTO trading_holidays(holiday_date, name)"
        " VALUES ('2026-12-07', 'テスト祝日')"
    )
    db.commit()
    assert trading_calendar.is_trading_day(db, date(2026, 12, 7)) is False


def test_is_trading_day_dec_31(db):
    # 12/31 は祝日行が無くても固定の年末休場。
    assert trading_calendar.is_trading_day(db, date(2026, 12, 31)) is False


def test_is_trading_day_jan_3(db):
    # 1/3 は祝日行が無くても固定の年始休場（12/31〜1/3）。
    assert trading_calendar.is_trading_day(db, date(2027, 1, 3)) is False


def test_is_trading_day_jan_4(db):
    # 2027-01-04（月）は年始休場明けの取引日。
    assert trading_calendar.is_trading_day(db, date(2027, 1, 4)) is True
