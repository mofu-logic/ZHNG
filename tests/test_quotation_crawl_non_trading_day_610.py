"""Issue #610: 株式相場表の自動取得を土日祝日に行わない。

仕様（Issue #610）:
- 名証・福証・札証の株式相場表の自動取得を、土日祝日には行わない。
- 祝日は trading_holidays で判定する。
- 前取引日分の取得は、次の営業日の朝に行う（現行の「朝9時以降に
  前取引日分を1日1回」の形を保つ）。失敗分の再試行も同じで、
  土日祝日に試行して試行回数を消費しない。

取得の成否そのもの（解析・保存）は #502 のテストが担保するため、
ここでは取得試行の有無と対象日だけを見る。fetch_pdf は常に失敗
するフェイクにし、試行されたURLと結果の (市場, 対象日) で判定
する。実時刻・実ネットワークには依存しない（試行記録の
created_at はDB既定値の実時刻で入るため、テスト内の時刻へ固定
する）。
"""
from contextlib import contextmanager
from datetime import date, datetime

from app.config import JST
from app.quotations import service as qsvc

MARKETS = ["名証", "札証", "福証"]  # sorted() 順


@contextmanager
def _db_ctx(conn):
    yield conn


def _crawl(db, now, fetched):
    """now 時点の自動取得を1回回し、結果を返す。

    試行記録の created_at は実時刻で入るため、この回で増えた行
    だけを now へ固定し、実日付に依存しないようにする。
    """
    before = db.execute(
        "SELECT COALESCE(MAX(id), 0) AS max_id FROM quotation_imports"
    ).fetchone()["max_id"]

    def fetch(url):
        fetched.append(url)
        raise RuntimeError("HTTP 404 (fake)")

    results = qsvc.crawl_due(
        lambda: _db_ctx(db), now, fetch_pdf=fetch,
        convert=lambda content: "")
    db.execute(
        "UPDATE quotation_imports SET created_at = %s WHERE id > %s",
        (now, before))
    db.commit()
    return results


def _attempts(db):
    return db.execute(
        "SELECT COUNT(*) AS c FROM quotation_imports").fetchone()["c"]


def _targets(results):
    return sorted(
        (r["market"], str(r["snap_date"])) for r in results)


def _seed_holiday(db, holiday):
    db.execute(
        "INSERT INTO trading_holidays(holiday_date, name)"
        " VALUES (%s, %s)", (holiday, "テスト祝日"))
    db.commit()


def test_crawl_skips_saturday(db):
    # 2026-12-19(土) 09:05: 前取引日12/18(金)分が未取得でも、
    # 土曜には取得しない。試行記録も残さない
    fetched = []
    results = _crawl(
        db, datetime(2026, 12, 19, 9, 5, tzinfo=JST), fetched)
    assert results == []
    assert fetched == []
    assert _attempts(db) == 0


def test_crawl_skips_sunday(db):
    # 2026-12-20(日) 09:05: 日曜も同様に取得しない
    fetched = []
    results = _crawl(
        db, datetime(2026, 12, 20, 9, 5, tzinfo=JST), fetched)
    assert results == []
    assert fetched == []
    assert _attempts(db) == 0


def test_crawl_skips_holiday(db):
    # 2026-12-21(月)が trading_holidays の祝日なら、平日でも
    # 取得しない（前取引日12/18(金)分が未取得でも）
    _seed_holiday(db, date(2026, 12, 21))
    fetched = []
    results = _crawl(
        db, datetime(2026, 12, 21, 9, 5, tzinfo=JST), fetched)
    assert results == []
    assert fetched == []
    assert _attempts(db) == 0


def test_crawl_fetches_friday_on_next_business_morning(db):
    # 土日は取得せず、次の営業日12/21(月)の朝9時以降に
    # 前取引日12/18(金)分を各市場1回取得する。土日分は対象に
    # ならない。朝9時前は従来どおり取得せず、同日中の再実行でも
    # 取得しない（1日1回）
    fetched = []
    for day in (19, 20):  # 土・日
        results = _crawl(
            db, datetime(2026, 12, day, 9, 5, tzinfo=JST), fetched)
        assert results == []
    assert fetched == []

    results = _crawl(
        db, datetime(2026, 12, 21, 8, 59, tzinfo=JST), fetched)
    assert results == []
    assert fetched == []

    results = _crawl(
        db, datetime(2026, 12, 21, 9, 0, tzinfo=JST), fetched)
    assert _targets(results) == [
        (market, "2026-12-18") for market in MARKETS]
    assert len(fetched) == 3
    assert all("20261218" in url for url in fetched)

    results = _crawl(
        db, datetime(2026, 12, 21, 10, 0, tzinfo=JST), fetched)
    assert results == []
    assert len(fetched) == 3


def test_crawl_fetches_before_holiday_on_next_business_morning(db):
    # 12/21(月)が祝日なら、12/18(金)分の取得は次の営業日
    # 12/22(火)の朝に行う。祝日分（12/21）は対象にならない
    _seed_holiday(db, date(2026, 12, 21))
    fetched = []
    results = _crawl(
        db, datetime(2026, 12, 21, 9, 5, tzinfo=JST), fetched)
    assert results == []
    assert fetched == []

    results = _crawl(
        db, datetime(2026, 12, 22, 9, 5, tzinfo=JST), fetched)
    assert _targets(results) == [
        (market, "2026-12-18") for market in MARKETS]
    assert len(fetched) == 3
    assert all("20261218" in url for url in fetched)


def test_crawl_weekday_fetches_previous_trading_day(db):
    # 平日は従来どおり: 12/18(金)の朝に前取引日12/17(木)分を
    # 各市場1回取得する
    fetched = []
    results = _crawl(
        db, datetime(2026, 12, 18, 9, 5, tzinfo=JST), fetched)
    assert _targets(results) == [
        (market, "2026-12-17") for market in MARKETS]
    assert len(fetched) == 3
    assert all("20261217" in url for url in fetched)


def test_crawl_retry_waits_over_weekend(db):
    # 12/18(金)の朝に失敗した12/17(木)分の再試行は土日に行わず、
    # 次の営業日12/21(月)の朝に、前取引日12/18(金)分と合わせて
    # 行う。土日で試行回数を消費しない
    fetched = []
    results = _crawl(
        db, datetime(2026, 12, 18, 9, 5, tzinfo=JST), fetched)
    assert _targets(results) == [
        (market, "2026-12-17") for market in MARKETS]
    assert _attempts(db) == 3

    for day in (19, 20):  # 土・日
        results = _crawl(
            db, datetime(2026, 12, day, 9, 5, tzinfo=JST), fetched)
        assert results == []
    assert len(fetched) == 3
    assert _attempts(db) == 3

    results = _crawl(
        db, datetime(2026, 12, 21, 9, 5, tzinfo=JST), fetched)
    assert _targets(results) == sorted(
        [(market, "2026-12-17") for market in MARKETS]
        + [(market, "2026-12-18") for market in MARKETS])
    assert len(fetched) == 9  # 初回3件＋次の営業日6件


def test_crawl_retry_waits_over_holiday(db):
    # 週中の祝日でも同じ: 12/22(火)の朝に失敗した12/21(月)分の
    # 再試行と前取引日12/22(火)分の取得は、祝日12/23(水)には
    # 行わず、次の営業日12/24(木)の朝に行う
    _seed_holiday(db, date(2026, 12, 23))
    fetched = []
    results = _crawl(
        db, datetime(2026, 12, 22, 9, 5, tzinfo=JST), fetched)
    assert _targets(results) == [
        (market, "2026-12-21") for market in MARKETS]
    assert _attempts(db) == 3

    results = _crawl(
        db, datetime(2026, 12, 23, 9, 5, tzinfo=JST), fetched)
    assert results == []
    assert len(fetched) == 3
    assert _attempts(db) == 3

    results = _crawl(
        db, datetime(2026, 12, 24, 9, 5, tzinfo=JST), fetched)
    assert _targets(results) == sorted(
        [(market, "2026-12-21") for market in MARKETS]
        + [(market, "2026-12-22") for market in MARKETS])
    assert len(fetched) == 9  # 初回3件＋次の営業日6件


def test_crawl_fetches_before_long_closure_on_next_business_morning(db):
    # 12/18(金)が最後の取引日で、12/21〜25(月〜金)が祝日、
    # 12/26・27土日と非取引日が9日続いても、次の営業日
    # 12/28(月)の朝に前取引日12/18分を各市場1回取得する。
    # 候補窓（従来は today-7日）から前取引日が外れても取得が
    # 落ちないこと。未試行のそれ以前の日付は対象にならない
    for day in range(21, 26):
        _seed_holiday(db, date(2026, 12, day))
    fetched = []
    for day in range(19, 28):  # 土日・祝日は取得しない
        results = _crawl(
            db, datetime(2026, 12, day, 9, 5, tzinfo=JST), fetched)
        assert results == []
    assert fetched == []
    assert _attempts(db) == 0

    results = _crawl(
        db, datetime(2026, 12, 28, 9, 5, tzinfo=JST), fetched)
    assert _targets(results) == [
        (market, "2026-12-18") for market in MARKETS]
    assert len(fetched) == 3
    assert all("20261218" in url for url in fetched)


def test_crawl_skips_fixed_year_end_closure(db):
    # 年末年始の固定休業日（12/31・1/2・1/3）は、平日でも
    # trading_holidays への登録なしに取得しない。曜日で落ちない
    # よう、12/31は2026年(木)、1/2・1/3は2029年(火・水)を使う
    fetched = []
    for moment in (
            datetime(2026, 12, 31, 9, 5, tzinfo=JST),
            datetime(2029, 1, 2, 9, 5, tzinfo=JST),
            datetime(2029, 1, 3, 9, 5, tzinfo=JST)):
        results = _crawl(db, moment, fetched)
        assert results == []
    assert fetched == []
    assert _attempts(db) == 0
