"""Issue #502: 配当予想・銘柄名・市場・業種のJ-Quants統一。

- 銘柄マスタ（/equities/master）はanalysis-indexが蓄積し、webは
  解析用DBの読み取りだけで解決する（APIキーはwebに渡さない）。
- 配当予想はJ-Quants財務サマリーの最新予想を正とし、開示日と
  12週間遅延を文脈・画面に明示する。取得できない銘柄の既存値は
  消さない。
- 夜間バッチ／手動取得は銘柄ごとのYahoo取得をやめ、J-Quants反映
  ＋日経平均（Yahoo、残存）だけにする。
"""
import asyncio
from datetime import date

import pytest

from app import main
from conftest import TEST_DB_URL, freeze_fetch_time
from test_fetch import make_fake_client
from test_jquants_487 import _row


MASTER_PAYLOAD = {
    "data": [
        {"Date": "2026-09-25", "Code": "99990", "CoName": "テスト銘柄",
         "CoNameEn": "Test", "S17": "9", "S17Nm": "情報通信・サービスその他",
         "S33": "5250", "S33Nm": "情報･通信業", "ScaleCat": "-",
         "Mkt": "0111", "MktNm": "プライム", "Mrgn": "1",
         "MrgnNm": "信用", "ProdCat": "011"},
        {"Date": "2026-09-25", "Code": "88880", "CoName": "候補銘柄",
         "CoNameEn": "Cand", "S17": "5", "S17Nm": "素材・化学",
         "S33": "3200", "S33Nm": "化学", "ScaleCat": "-",
         "Mkt": "0112", "MktNm": "スタンダード", "Mrgn": "1",
         "MrgnNm": "信用", "ProdCat": "011"},
    ]
}


def _seed_master(db):
    from app.jquants_master import (
        ensure_master_schema, parse_master_payload, store_master_rows)
    ensure_master_schema(db)
    store_master_rows(db, parse_master_payload(MASTER_PAYLOAD))
    db.commit()


def _seed_fins(db):
    """9999: 配当予想55円（開示日2026-09-24）、予想EPS110円。"""
    from app.jquants_fins import (
        ensure_jquants_schema, parse_fins_payload, store_rows)
    ensure_jquants_schema(db)
    store_rows(db, parse_fins_payload({"data": [_row(
        disc_date="2026-09-24", FEPS="110", FDivAnn="55")]}))
    db.commit()


def test_parse_master_payload_and_labels():
    from app.jquants_master import (
        industry_label, market_label, parse_master_payload)
    rows = parse_master_payload(MASTER_PAYLOAD)
    assert rows[0]["stock_code"] == "9999"
    assert rows[0]["name"] == "テスト銘柄"
    assert rows[0]["as_of_date"] == date(2026, 9, 25)
    assert market_label(rows[0]) == "東証（プライム）"
    # 33業種の表記揺れは東証の正式名へ寄せる
    assert industry_label(rows[0]) == "情報・通信業"
    with pytest.raises(ValueError):
        parse_master_payload({"data": []})
    with pytest.raises(ValueError):
        parse_master_payload({"nope": 1})


def test_master_lookup_uses_latest_as_of(db):
    from app.jquants_master import lookup_master
    _seed_master(db)
    row = lookup_master(db, "9999")
    assert row["name"] == "テスト銘柄"
    assert lookup_master(db, "0000") is None


def test_resolve_one_quote_from_jquants_and_quotation_close(db, monkeypatch):
    """登録時の解決はJ-Quantsマスタ＋相場表の最新終値で行う。"""
    from app import stock_resolve
    _seed_master(db)
    _seed_fins(db)
    db.execute(
        "INSERT INTO daily_snapshots(code, snap_date, close_price,"
        " prev_close) VALUES ('9999', '2026-12-17', 1100, 1000)")
    db.commit()
    monkeypatch.setattr(stock_resolve, "_analysis_db", lambda: _conn(db))
    monkeypatch.setattr(stock_resolve, "_main_db", lambda: _conn(db))
    market, name, price, fields = asyncio.run(
        stock_resolve.fetch_one_quote("9999", allow_no_price=True))
    assert market == "東証（プライム）"
    assert name == "テスト銘柄"
    assert price == 1100.0
    assert fields["前日終値"] == 1000.0
    assert fields["1株配当（会社予想）"] == 55.0
    assert fields["配当利回り（会社予想）"] == pytest.approx(5.0)
    assert fields["PER（会社予想）"] == pytest.approx(10.0)
    assert fields["業種"] == "情報・通信業"
    assert fields["配当予想開示日"] == date(2026, 9, 24)


def _conn(db):
    class _Ctx:
        def __enter__(self):
            return db

        def __exit__(self, *exc):
            return False
    return _Ctx()


def test_resolve_unknown_code_is_error_with_reason(db, monkeypatch):
    from app import stock_resolve
    _seed_master(db)
    monkeypatch.setattr(stock_resolve, "_analysis_db", lambda: _conn(db))
    monkeypatch.setattr(stock_resolve, "_main_db", lambda: _conn(db))
    with pytest.raises(RuntimeError, match="J-Quants"):
        asyncio.run(stock_resolve.fetch_one_quote(
            "0000", allow_no_price=True))


def test_fetch_all_applies_jquants_and_nikkei_only(db, monkeypatch):
    """夜間バッチは銘柄ページを取らず、J-Quants反映＋日経だけ。"""
    freeze_fetch_time(monkeypatch)
    main._fetch_lock = asyncio.Lock()
    _seed_master(db)
    _seed_fins(db)
    db.execute(
        "INSERT INTO stocks(code, name, market, industry)"
        " VALUES ('9999', '旧名称', '東証', NULL),"
        " ('7777', '東証外銘柄', '名証', '化学')")
    db.execute(
        "INSERT INTO holdings(code, account_type, avg_price, shares)"
        " VALUES ('9999', '特定', 800, 100), ('7777', '特定', 800, 100)")
    db.execute(
        "INSERT INTO dividend_benefits(code, dividend_forecast,"
        " dividend_auto) VALUES ('9999', 50, 50), ('7777', 30, 30)")
    db.execute(
        "INSERT INTO daily_snapshots(code, snap_date, close_price)"
        " VALUES ('9999', '2026-11-25', 1100)")
    db.commit()

    requested = []
    base = make_fake_client()

    class RecordingClient(base):
        async def get(self, url):
            requested.append(url)
            return await super().get(url)

    monkeypatch.setattr(main.httpx, "AsyncClient", RecordingClient)
    from app import fetch_service
    monkeypatch.setattr(
        fetch_service, "_analysis_db_factory", lambda: (lambda: _conn(db)))
    asyncio.run(main.fetch_all("batch"))

    # Yahooへの取得は日経平均（998407.O）だけ（祝日CSVは別系統）
    assert [u for u in requested if "yahoo" in u] == [
        "https://finance.yahoo.co.jp/quote/998407.O"]
    stock = db.execute(
        "SELECT * FROM stocks WHERE code = '9999'").fetchone()
    assert stock["name"] == "テスト銘柄"
    assert stock["market"] == "東証（プライム）"
    assert stock["industry"] == "情報・通信業"
    # マスタに無い既存銘柄は上書きしない
    other = db.execute(
        "SELECT * FROM stocks WHERE code = '7777'").fetchone()
    assert other["name"] == "東証外銘柄"
    assert other["market"] == "名証"
    div = db.execute(
        "SELECT * FROM dividend_benefits WHERE code = '9999'").fetchone()
    assert float(div["dividend_auto"]) == 55.0
    assert div["dividend_disc_date"] == date(2026, 9, 24)
    # J-Quantsに無い銘柄の配当は消さない
    div2 = db.execute(
        "SELECT * FROM dividend_benefits WHERE code = '7777'").fetchone()
    assert float(div2["dividend_auto"]) == 30.0
    change = db.execute(
        "SELECT * FROM dividend_changes WHERE code = '9999'").fetchone()
    assert float(change["old_div"]) == 50.0
    assert float(change["new_div"]) == 55.0
    snap = db.execute(
        "SELECT * FROM daily_snapshots WHERE code = '9999'"
        " AND snap_date = '2026-11-25'").fetchone()
    assert float(snap["dividend_forecast"]) == 55.0
    assert float(snap["dividend_yield"]) == pytest.approx(5.0)
    assert float(snap["per"]) == pytest.approx(10.0)
    assert snap["dividend_disc_date"] == date(2026, 9, 24)
    nikkei = db.execute(
        "SELECT * FROM daily_snapshots WHERE code = 'N225'").fetchone()
    assert nikkei is not None
    run = db.execute("SELECT * FROM fetch_runs").fetchone()
    assert run["ok_count"] == 2
    assert run["ng_count"] == 0


def test_ai_context_dividend_wording_is_jquants(db):
    from app.core.ai_context import _benefit_lines, _collect_dividend
    db.execute(
        "INSERT INTO dividend_benefits(code, dividend_forecast,"
        " dividend_auto, dividend_disc_date)"
        " VALUES ('9999', 55, 55, '2026-09-24')")
    db.commit()
    selected = _collect_dividend(db, "9999")
    assert "J-Quants" in selected["source"]
    assert "Yahoo" not in selected["source"]
    assert "2026-09-24" in selected["source"]
    assert "12週間遅延" in selected["source"]
    lines = _benefit_lines(db, "9999", price=1100.0)
    text = "\n".join(lines)
    assert "会社予想" in text
    assert "開示日: 2026-09-24" in text
    assert "12週間遅延" in text


def test_forecast_text_dividend_is_not_reference():
    from app.jquants_fins import format_forecast_text
    from app.jquants_fins import parse_fins_payload
    row = parse_fins_payload({"data": [_row(
        disc_date="2026-09-24", FEPS="110", FDivAnn="55")]})[0]
    row["dividend_disc_date"] = date(2026, 9, 24)
    text = format_forecast_text(row)
    assert "年間配当予想（参考）" not in text
    assert "配当予想の正はYahoo" not in text
    assert "12週間遅延" in text


def test_master_page_shows_dividend_disc_date(client, db):
    db.execute(
        "INSERT INTO stocks(code, name, market)"
        " VALUES ('9999', 'テスト銘柄', '東証（プライム）')")
    db.execute(
        "INSERT INTO dividend_benefits(code, dividend_forecast,"
        " dividend_auto, dividend_disc_date)"
        " VALUES ('9999', 55, 55, '2026-09-24')")
    db.commit()
    page = client.get("/master").text
    assert "1株配当（会社予想）" in page
    assert "配当予想の開示日" in page
    assert "2026-09-24" in page
    assert "12週間遅延" in page


# ------------------------------------------------- 銘柄マスタ取得（analysis-index）

def _analysis_factory():
    import psycopg
    from psycopg.rows import dict_row
    return lambda: psycopg.connect(TEST_DB_URL, row_factory=dict_row)


def test_sync_master_skips_without_key_or_db(monkeypatch):
    from app.jquants_master_fetch import sync_jquants_master
    monkeypatch.delenv("JQUANTS_API_KEY", raising=False)
    summary = asyncio.run(sync_jquants_master())
    assert summary["status"] == "skipped"
    monkeypatch.delenv("ANALYSIS_DATABASE_URL", raising=False)
    summary = asyncio.run(sync_jquants_master(api_key="dummy"))
    assert summary["status"] == "skipped"


def test_sync_master_stores_and_skips_same_day(db, monkeypatch):
    from app import jquants_master_fetch
    from app.jquants_master import lookup_master

    class FakeResponse:
        status_code = 200

        def json(self):
            return MASTER_PAYLOAD

    class FakeClient:
        def __init__(self, timeout=None):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *exc):
            return False

        async def get(self, url, params=None, headers=None):
            assert headers["x-api-key"] == "dummy"
            return FakeResponse()

    monkeypatch.setattr(jquants_master_fetch.httpx, "AsyncClient",
                        FakeClient)
    summary = asyncio.run(jquants_master_fetch.sync_jquants_master(
        db=_analysis_factory(), api_key="dummy", today=date(2026, 12, 18)))
    assert summary["status"] == "ok"
    assert summary["stored_rows"] == 2
    assert lookup_master(db, "9999")["name"] == "テスト銘柄"
    # 同日2回目はAPIを呼ばず省略する
    summary = asyncio.run(jquants_master_fetch.sync_jquants_master(
        db=_analysis_factory(), api_key="dummy", today=date(2026, 12, 18)))
    assert summary["status"] == "ok"
    assert summary["stored_rows"] == 0


def test_sync_master_http_failure_is_summary(db, monkeypatch):
    from app import jquants_master_fetch

    class FakeResponse:
        status_code = 429

        def json(self):
            return {}

    class FakeClient:
        def __init__(self, timeout=None):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *exc):
            return False

        async def get(self, url, params=None, headers=None):
            return FakeResponse()

    monkeypatch.setattr(jquants_master_fetch.httpx, "AsyncClient",
                        FakeClient)
    summary = asyncio.run(jquants_master_fetch.sync_jquants_master(
        db=_analysis_factory(), api_key="dummy", today=date(2026, 12, 18)))
    assert summary["status"] == "failed"
    assert "429" in summary["reason"]
    assert "dummy" not in summary["reason"]


def test_master_loop_pacing(monkeypatch):
    from datetime import datetime

    from app import jquants_master_fetch
    from app.timezones import JST
    summaries = [{"status": "failed"}, {"status": "skipped"},
                 {"status": "ok"}]
    sleeps = []

    async def fake_sync(**kwargs):
        return summaries.pop(0)

    async def fake_sleep(seconds):
        sleeps.append(seconds)

    monkeypatch.setattr(jquants_master_fetch, "sync_jquants_master",
                        fake_sync)
    asyncio.run(jquants_master_fetch.jquants_master_loop(
        sleep=fake_sleep,
        now_fn=lambda: datetime(2026, 12, 18, 12, 0, tzinfo=JST),
        max_cycles=3))
    assert sleeps[0] == 1800
    assert sleeps[1] == 3600
    assert sleeps[2] == 13 * 3600


def test_analysis_index_cli_sync_master(monkeypatch):
    from app import analysis_index

    async def ok_sync(**kwargs):
        return {"status": "ok", "stored_rows": 2}

    monkeypatch.setattr(analysis_index, "sync_jquants_master", ok_sync)
    assert analysis_index.main(["sync-jquants-master"]) == 0


def test_resolve_without_quotation_close(db, monkeypatch):
    from app import stock_resolve
    _seed_master(db)
    monkeypatch.setattr(stock_resolve, "_analysis_db", lambda: _conn(db))
    monkeypatch.setattr(stock_resolve, "_main_db", lambda: _conn(db))
    # 価格不要なら相場表終値が無くても解決できる
    market, name, price, fields = asyncio.run(
        stock_resolve.fetch_one_quote("9999", allow_no_price=True))
    assert price is None
    assert name == "テスト銘柄"
    # 価格必須では理由付きで中止する
    with pytest.raises(RuntimeError, match="株式相場表"):
        asyncio.run(stock_resolve.fetch_one_quote("9999"))


def test_analysis_db_factory_unset_and_broken(monkeypatch):
    from app.analysis_db import analysis_db_conn, analysis_db_factory
    monkeypatch.delenv("ANALYSIS_DATABASE_URL", raising=False)
    with pytest.raises(RuntimeError, match="未設定"):
        analysis_db_factory()

    def broken():
        raise OSError("connect failed")

    with pytest.raises(RuntimeError, match="接続できませんでした"):
        with analysis_db_conn(broken):
            pass


def test_master_labels_other_market_and_industry():
    from app.jquants_master import industry_label, market_label
    row = {"market_name": "その他", "sector33_name": "その他"}
    assert market_label(row) == "東証"
    assert industry_label(row) == "その他"
    assert industry_label({"sector33_name": None}) is None
    assert market_label({"market_name": None}) == "東証"


def test_sync_master_pagination_and_bad_json(db, monkeypatch):
    from app import jquants_master_fetch

    class FakeResponse:
        def __init__(self, payload):
            self.status_code = 200
            self._payload = payload

        def json(self):
            return self._payload

    pages = [
        {**MASTER_PAYLOAD, "pagination_key": "next"},
        {"data": [MASTER_PAYLOAD["data"][1]]},
    ]

    class FakeClient:
        def __init__(self, timeout=None):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *exc):
            return False

        async def get(self, url, params=None, headers=None):
            return FakeResponse(pages.pop(0))

    monkeypatch.setattr(jquants_master_fetch.httpx, "AsyncClient",
                        FakeClient)
    summary = asyncio.run(jquants_master_fetch.sync_jquants_master(
        db=_analysis_factory(), api_key="dummy",
        today=date(2026, 12, 18)))
    assert summary["status"] == "ok"
    assert summary["stored_rows"] == 3


def test_apply_keeps_existing_industry_for_other(db):
    # 業種「その他」（ETF・REIT等）では既存業種を残す
    from app.jquants_apply import apply_jquants_updates
    from app.jquants_master import (
        ensure_master_schema, parse_master_payload, store_master_rows)
    payload = {"data": [{
        "Date": "2026-09-25", "Code": "99990", "CoName": "テスト銘柄",
        "MktNm": "その他", "S33Nm": "その他"}]}
    ensure_master_schema(db)
    store_master_rows(db, parse_master_payload(payload))
    db.execute(
        "INSERT INTO stocks(code, name, market, industry)"
        " VALUES ('9999', '旧', '東証', 'REIT')")
    db.execute(
        "INSERT INTO holdings(code, account_type, avg_price, shares)"
        " VALUES ('9999', '特定', 800, 100)")
    db.commit()
    result = apply_jquants_updates(db, db)
    assert result["ok"] == 1
    row = db.execute(
        "SELECT industry, market FROM stocks WHERE code='9999'"
    ).fetchone()
    assert row["industry"] == "REIT"
    assert row["market"] == "東証"
