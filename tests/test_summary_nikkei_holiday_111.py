"""Issue #111: サマリー画面の日経平均の休場日注記のテスト。

表示日（JST の今日）が休場日のときだけ、サマリー画面（/summary）の
「日経平均」セクションに
「本日（MM/DD）は休場日のため、直近の取引日（MM/DD）の終値を
表示しています。」
という注記を出す。通常日には何も出さず、日経平均のデータが無い
場合は従来の「データはまだありません」の表示のみで注記は出さない。

今日の日付は、画面ハンドラ（app.routes.pages.summary）が同モジュールの
datetime.now(JST) で得る設計を前提に、conftest の freeze_fetch_time と
同じ流儀の FrozenDateTime クラスで summary モジュールの datetime 属性を
monkeypatch して固定する（conftest 自体は変更しない）。

取引日判定は app.trading_calendar の公開関数
is_trading_day(conn, d)（保持済み祝日データを読み、その日が取引日なら
True を返す）を使う設計を前提に、その単体テストも書く。

latest_date は N225 以外のスナップショットの最新日で決まるため、
日経（N225）のスナップショットだけでなく保有銘柄のスナップショットも
同じ日にシードする。
"""
from datetime import date, datetime

from app import trading_calendar
from app.config import JST
from app.routes.pages import summary as summary_module
from conftest import seed_stock_holding


def _freeze_today(monkeypatch, today):
    """summary モジュールの datetime を today の正午（JST）に固定する。"""
    moment = datetime(today.year, today.month, today.day, 12, 0, tzinfo=JST)

    class FrozenDateTime(datetime):
        @classmethod
        def now(cls, tz=None):
            if tz is None:
                return moment.replace(tzinfo=None)
            return moment.astimezone(tz)

    # 実装前は summary モジュールに datetime 属性がまだ無いため、
    # raising=False で差し替え自体をセットアップエラーにしない。
    # 注記が出ないこと（アサーション）で失敗させるのが本テストの目的。
    monkeypatch.setattr(
        summary_module, "datetime", FrozenDateTime, raising=False
    )


def _seed_snapshots(db, snap_date, with_nikkei=True):
    """保有銘柄と（任意で）日経平均のスナップショットを snap_date に入れる。"""
    seed_stock_holding(db)
    db.execute(
        "INSERT INTO daily_snapshots(code, snap_date, close_price, prev_close)"
        " VALUES ('9999', %s, 1000, 900)",
        (snap_date,),
    )
    if with_nikkei:
        db.execute(
            "INSERT INTO daily_snapshots(code, snap_date, close_price,"
            " prev_close) VALUES ('N225', %s, 58000, 57000)",
            (snap_date,),
        )
    db.commit()


def test_summary_holiday_note_on_saturday(client, db, monkeypatch):
    # 2026-12-05 は土曜日（休場日）。直近の取引日は 2026-12-04（金）。
    _freeze_today(monkeypatch, date(2026, 12, 5))
    _seed_snapshots(db, date(2026, 12, 4))

    r = client.get("/summary")

    assert r.status_code == 200
    assert (
        "本日（12/05）は休場日のため、直近の取引日（12/04）の"
        "終値を表示しています。"
    ) in r.text


def test_summary_holiday_note_on_holiday(client, db, monkeypatch):
    # 2026-12-07（月）を trading_holidays に入れた祝日（休場日）にする。
    # 直近の取引日は 2026-12-04（金）。
    db.execute(
        "INSERT INTO trading_holidays(holiday_date, name)"
        " VALUES ('2026-12-07', 'テスト祝日')"
    )
    db.commit()
    _freeze_today(monkeypatch, date(2026, 12, 7))
    _seed_snapshots(db, date(2026, 12, 4))

    r = client.get("/summary")

    assert r.status_code == 200
    assert (
        "本日（12/07）は休場日のため、直近の取引日（12/04）の"
        "終値を表示しています。"
    ) in r.text


def test_summary_holiday_note_on_year_end_closure(client, db, monkeypatch):
    # 2026-12-31（木）は祝日行が無くても固定の年末休場（12/31〜1/3）。
    # 直近の取引日は 2026-12-30（水）。
    _freeze_today(monkeypatch, date(2026, 12, 31))
    _seed_snapshots(db, date(2026, 12, 30))

    r = client.get("/summary")

    assert r.status_code == 200
    assert (
        "本日（12/31）は休場日のため、直近の取引日（12/30）の"
        "終値を表示しています。"
    ) in r.text


def test_summary_no_holiday_note_on_trading_day(client, db, monkeypatch):
    # 2026-12-04（金）は通常の取引日なので、休場注記は出さない。
    _freeze_today(monkeypatch, date(2026, 12, 4))
    _seed_snapshots(db, date(2026, 12, 3))

    r = client.get("/summary")

    assert r.status_code == 200
    assert "休場日" not in r.text


def test_summary_no_holiday_note_without_nikkei_data(client, db, monkeypatch):
    # 休場日でも日経平均のデータが無い場合は、従来の
    # 「データはまだありません」の表示のみで休場注記は出さない。
    _freeze_today(monkeypatch, date(2026, 12, 5))
    _seed_snapshots(db, date(2026, 12, 4), with_nikkei=False)

    r = client.get("/summary")

    assert r.status_code == 200
    assert "日経平均のデータはまだありません" in r.text
    assert "休場日" not in r.text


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
