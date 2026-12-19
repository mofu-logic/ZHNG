"""Issue #487: J-Quants無料APIの蓄積基盤とAI相談への予想供給。

仕様（2026-12-16、ろじさん決定）:
- 全銘柄分を蓄積。無料枠は過去2年・12週間遅延。株価の置き換えではなく
  業績予想・配当予想・財務の補完。実績はEDINETを正、予想はJ-Quantsを
  正、配当予想もJ-Quantsを正とする（#502）。
- DBは解析用DB（stock_analysis）に同居。コンテナは既存 edinet-index に
  相乗りし analysis-index へ改名。役割は「解析データの取得と蓄積」。
  将来夜間バッチも寄せる方向だが今回は移さない（記録のみ）。
- 取得は解析コンテナの常駐ループに相乗りし開示日の差分だけ取る。
  初回は過去2年分を新しい日からさかのぼって埋める。専用枠60回/分の
  半分程度（2秒間隔）を目安にし、進捗保存で再開可能にする。
- 保存は開示単位（DiscNo）で冪等、修正開示も残す。最新予想は開示日が
  新しいものを正とする。全銘柄分を保存する。
- EDINET側を塞がないようタスク分離と失敗隔離。失敗は理由付きでログに
  記録し、キー・数値の内容は出さない。
- AI相談の文脈に最新予想（売上・営業利益・純利益・EPS・配当）と開示日
  を、予想であること・開示日・12週間遅延と
  一緒に渡す。webは解析用DBの読み取りだけでAPIキーを持たない。
- 取得失敗・未蓄積で相談を落とさず、不足を明示する。

実ネットワーク・実時刻には依存しない（httpxはフェイク、today/sleep注入）。
"""
import asyncio
import os
import subprocess
import sys
from datetime import date, datetime, time
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace

import httpx
import psycopg
import pytest
from psycopg.conninfo import conninfo_to_dict, make_conninfo
from psycopg.rows import dict_row

from conftest import DB_AVAILABLE, TEST_DB_URL, WEB_DIR, scratch_db_url

REPO_ROOT = Path(__file__).resolve().parent.parent
TEST_KEY = "test-jquants-key-0000"
TODAY = date(2026, 12, 16)
AVAILABLE_TO = date(2026, 9, 23)  # TODAY の84日（12週間）前


def _row(disc_no="202607310001", code="99990", disc_date="2026-07-31",
         **overrides):
    row = {
        "DiscDate": disc_date, "DiscTime": "15:45:00", "Code": code,
        "DiscNo": disc_no, "DocType": "1QFinancialStatements_Consolidated_JP",
        "CurPerType": "1Q", "CurFYSt": "2026-04-01", "CurFYEn": "2027-03-31",
        "CurPerSt": "2026-04-01", "CurPerEn": "2026-06-30",
        "NxtFYSt": "", "NxtFYEn": "",
        "Sales": "1000000000", "OP": "100000000", "NP": "70000000",
        "EPS": "70.00",
        "FSales": "5000000000", "FOP": "600000000", "FNP": "400000000",
        "FEPS": "400.00", "FDivAnn": "50", "FDivFY": "25",
        "NxFSales": "", "NxFOP": "", "NxFNp": "", "NxFEPS": "",
        "NxFDivAnn": "", "NxFDivFY": "",
    }
    row.update(overrides)
    return row


# ------------------------------------------------------------ 純粋関数

def test_parse_fins_payload_normalizes_code_and_numbers():
    from app.jquants_fins import parse_fins_payload
    rows = parse_fins_payload({"data": [_row(), _row(
        disc_no="202607310002", code="130A0", FSales="", FEPS="-12.5")]})
    assert rows[0]["stock_code"] == "9999"
    assert rows[0]["code"] == "99990"
    assert rows[0]["disc_date"] == date(2026, 7, 31)
    assert rows[0]["disc_time"] == time(15, 45)
    assert rows[0]["f_sales"] == Decimal("5000000000")
    assert rows[0]["f_div_ann"] == Decimal("50")
    assert rows[0]["nx_f_sales"] is None
    assert rows[0]["payload"]["DiscNo"] == "202607310001"
    assert rows[1]["stock_code"] == "130A"
    assert rows[1]["f_sales"] is None
    assert rows[1]["f_eps"] == Decimal("-12.5")


@pytest.mark.parametrize("payload", [
    [], {}, {"data": {}}, {"data": [{"Code": "99990"}]},
    {"data": [_row(DiscDate="2026/07/31")]},
    {"data": [_row(FSales="abc")]},
])
def test_parse_fins_payload_rejects_invalid(payload):
    from app.jquants_fins import parse_fins_payload
    with pytest.raises(ValueError):
        parse_fins_payload(payload)


def test_available_to_is_twelve_weeks_before_today():
    from app.jquants_fins import available_to, backfill_from
    assert available_to(TODAY) == AVAILABLE_TO
    assert backfill_from(AVAILABLE_TO) == date(2024, 9, 23)
    assert backfill_from(date(2028, 2, 29)) == date(2026, 2, 28)


def test_format_forecast_text_marks_forecast_delay_and_dividend_reference():
    from app.jquants_fins import format_forecast_text, parse_fins_payload
    row = parse_fins_payload({"data": [_row()]})[0]
    text = format_forecast_text(row)
    assert "予想" in text and "実績ではない" in text
    assert "2026-07-31" in text          # 開示日
    assert "12週間" in text              # 遅延の明示
    assert "5,000百万円" in text         # 売上予想（円→百万円）
    assert "600百万円" in text           # 営業利益予想
    assert "400百万円" in text           # 純利益予想
    assert "400" in text and "EPS" in text
    assert "50" in text and "配当" in text
    assert "Yahoo" not in text  # 配当予想の正もJ-Quants（#502）
    assert "配当予想の正もこの値" in text
    assert "2026-04-01" in text and "2027-03-31" in text  # 対象期間


def test_format_forecast_text_next_year_and_missing_fields():
    from app.jquants_fins import format_forecast_text, parse_fins_payload
    row = parse_fins_payload({"data": [_row(
        FSales="", FOP="", FNP="", FEPS="", FDivAnn="", FDivFY="",
        NxFSales="6000000000", NxFOP="", NxFNp="", NxFEPS="",
        NxFDivAnn="55", NxtFYSt="2027-04-01", NxtFYEn="2028-03-31")]})[0]
    text = format_forecast_text(row)
    assert "翌期" in text
    assert "6,000百万円" in text
    assert "2027-04-01" in text and "2028-03-31" in text
    assert "未開示" in text  # 欠けた予想項目は不足として明示


def test_parse_fins_payload_accepts_official_nx_f_np_name():
    # J-Quants公式仕様の翌期純利益は NxFNp（当期 FNP と不規則）。
    # 旧表記 NxFNP のみのペイロードも受け入れる。
    from app.jquants_fins import format_forecast_text, parse_fins_payload
    base = dict(FSales="", FOP="", FNP="", FEPS="",
                FDivAnn="", FDivFY="", NxFSales="6000000000",
                NxtFYSt="2027-04-01", NxtFYEn="2028-03-31")
    row = parse_fins_payload({"data": [_row(NxFNp="450000000", **base)]})[0]
    assert row["nx_f_np"] == Decimal("450000000")
    text = format_forecast_text(row)
    assert "純利益予想: 450百万円" in text
    legacy = _row(**base)
    del legacy["NxFNp"]
    legacy["NxFNP"] = "450000000"
    row = parse_fins_payload({"data": [legacy]})[0]
    assert row["nx_f_np"] == Decimal("450000000")


@pytest.mark.parametrize("value", ["NaN", "Infinity", "-Infinity"])
def test_parse_fins_payload_rejects_non_finite_numbers(value):
    from app.jquants_fins import parse_fins_payload
    with pytest.raises(ValueError):
        parse_fins_payload({"data": [_row(FSales=value)]})


def test_format_forecast_text_dividend_only_uses_its_period():
    # 業績予想が無く当期の配当予想だけある開示は、当期として出す。
    from app.jquants_fins import format_forecast_text, parse_fins_payload
    row = parse_fins_payload({"data": [_row(
        FSales="", FOP="", FNP="", FEPS="",
        FDivAnn="60", FDivFY="30")]})[0]
    text = format_forecast_text(row)
    assert "当期予想" in text
    assert "年間配当予想: 60円" in text
    row = parse_fins_payload({"data": [_row(
        FSales="", FOP="", FNP="", FEPS="",
        FDivAnn="", FDivFY="", NxFDivAnn="55", NxFDivFY="27",
        NxtFYSt="2027-04-01", NxtFYEn="2028-03-31")]})[0]
    text = format_forecast_text(row)
    assert "翌期予想" in text
    assert "年間配当予想: 55円" in text


# ------------------------------------------------------------ fixtures

class _FakeResponse:
    def __init__(self, status_code=200, payload=None):
        self.status_code = status_code
        self._payload = payload

    def json(self):
        if self._payload is None:
            raise ValueError("not json")
        return self._payload


class _FakeJQuantsHttp:
    """jquants_fetch.httpx の差し替え。日付ごとの応答を返す。"""

    def __init__(self):
        self.responses = {}   # date str -> _FakeResponse | Exception | list
        self.requests = []    # {"url", "params", "headers"}

    def requested_dates(self):
        return [r["params"].get("date") for r in self.requests]

    def namespace(self):
        fake = self

        class _FakeAsyncClient:
            def __init__(self, **kwargs):
                pass

            async def __aenter__(self):
                return self

            async def __aexit__(self, *exc):
                return False

            async def get(self, url, params=None, headers=None, **kwargs):
                fake.requests.append({
                    "url": str(url), "params": dict(params or {}),
                    "headers": dict(headers or {})})
                outcome = fake.responses.get(
                    (params or {}).get("date"),
                    _FakeResponse(payload={"data": []}))
                if isinstance(outcome, list):
                    outcome = outcome.pop(0)
                if isinstance(outcome, Exception):
                    raise outcome
                return outcome

        return SimpleNamespace(
            AsyncClient=_FakeAsyncClient, HTTPError=httpx.HTTPError)


@pytest.fixture()
def jq_env(monkeypatch):
    from app import jquants_fetch
    http = _FakeJQuantsHttp()
    events = []
    sleeps = []

    async def fake_sleep(seconds):
        sleeps.append(seconds)

    monkeypatch.setattr(jquants_fetch, "httpx", http.namespace())
    monkeypatch.setattr(
        jquants_fetch, "emit_event",
        lambda event, severity="INFO", **attrs: events.append(
            {"event": event, "severity": severity,
             "attributes": dict(attrs)}))
    monkeypatch.delenv("JQUANTS_API_KEY", raising=False)
    monkeypatch.delenv("ANALYSIS_DATABASE_URL", raising=False)
    return SimpleNamespace(http=http, events=events, sleeps=sleeps,
                           sleep=fake_sleep)


def _analysis_test_db_url():
    base = conninfo_to_dict(TEST_DB_URL).get("dbname") or "stock_test"
    return scratch_db_url(f"{base}_analysis")


def _ensure_analysis_test_db():
    base = conninfo_to_dict(TEST_DB_URL).get("dbname") or "stock_test"
    parts = conninfo_to_dict(TEST_DB_URL)
    parts["dbname"] = "postgres"
    with psycopg.connect(make_conninfo(**parts), autocommit=True) as admin:
        exists = admin.execute(
            "SELECT 1 FROM pg_database WHERE datname = %s",
            (f"{base}_analysis",)).fetchone()
        if not exists:
            admin.execute(f'CREATE DATABASE "{base}_analysis"')


@pytest.fixture()
def jq_db():
    if not DB_AVAILABLE:
        pytest.skip("test database not available (set TEST_DATABASE_URL)")
    _ensure_analysis_test_db()
    conn = psycopg.connect(_analysis_test_db_url(), row_factory=dict_row)
    from app.jquants_fins import ensure_jquants_schema
    ensure_jquants_schema(conn)
    conn.commit()
    conn.execute("TRUNCATE jquants_fins_summary, jquants_fetch_progress")
    conn.commit()
    yield conn
    conn.close()


def _db_factory():
    return psycopg.connect(_analysis_test_db_url(), row_factory=dict_row)


def _progress(conn):
    conn.commit()
    return conn.execute(
        "SELECT * FROM jquants_fetch_progress WHERE id = 1").fetchone()


def _stored(conn):
    conn.commit()
    return conn.execute(
        "SELECT * FROM jquants_fins_summary ORDER BY disc_no").fetchall()


def _sync(env, **kwargs):
    from app.jquants_fetch import sync_jquants_fins
    kwargs.setdefault("db", _db_factory)
    kwargs.setdefault("api_key", TEST_KEY)
    kwargs.setdefault("today", TODAY)
    kwargs.setdefault("interval_seconds", 0)
    kwargs.setdefault("sleep", env.sleep)
    return asyncio.run(sync_jquants_fins(**kwargs))


def _assert_no_key_leak(env, *texts):
    for text in texts:
        assert TEST_KEY not in str(text)
    assert TEST_KEY not in str(env.events)


# ------------------------------------------------------------ 取得・蓄積

def test_first_sync_backfills_from_newest_available_date(jq_db, jq_env):
    jq_env.http.responses["2026-09-23"] = _FakeResponse(payload={"data": [
        _row(disc_no="A1", disc_date="2026-09-23"),
        _row(disc_no="A2", code="130A0", disc_date="2026-09-23")]})
    summary = _sync(jq_env, max_days=3)
    assert summary["status"] == "ok"
    # 12週間遅延の境界（2026-09-23）から新しい順にさかのぼる
    assert jq_env.http.requested_dates() == [
        "2026-09-23", "2026-09-22", "2026-09-21"]
    assert summary["fetched_days"] == 3
    assert summary["stored_rows"] == 2
    assert summary["backfill_remaining_days"] > 0
    progress = _progress(jq_db)
    assert progress["latest_fetched_date"] == AVAILABLE_TO
    assert progress["backfill_next_date"] == date(2026, 9, 20)
    # 全銘柄分を保存する（登録銘柄で絞らない）
    assert {r["stock_code"] for r in _stored(jq_db)} == {"9999", "130A"}
    # 認証は x-api-key ヘッダー、URLにキーを含めない
    first = jq_env.http.requests[0]
    assert first["headers"].get("x-api-key") == TEST_KEY
    assert TEST_KEY not in first["url"]
    _assert_no_key_leak(jq_env, summary)


def test_sync_resumes_backfill_from_progress(jq_db, jq_env):
    _sync(jq_env, max_days=3)
    jq_env.http.requests.clear()
    summary = _sync(jq_env, max_days=2)
    assert summary["status"] == "ok"
    assert jq_env.http.requested_dates() == ["2026-09-20", "2026-09-19"]
    assert _progress(jq_db)["backfill_next_date"] == date(2026, 9, 18)


def test_sync_forward_diff_after_backfill_done(jq_db, jq_env):
    jq_db.execute(
        "INSERT INTO jquants_fetch_progress"
        "(id, latest_fetched_date, backfill_next_date, backfill_from_date)"
        " VALUES (1, %s, %s, %s)",
        (date(2026, 9, 20), date(2024, 9, 19), date(2024, 9, 20)))
    jq_db.commit()
    summary = _sync(jq_env)
    assert summary["status"] == "ok"
    # 前回取得日を含めて境界まで差分だけ取る（再取得は冪等）
    assert jq_env.http.requested_dates() == [
        "2026-09-20", "2026-09-21", "2026-09-22", "2026-09-23"]
    assert summary["backfill_remaining_days"] == 0
    assert _progress(jq_db)["latest_fetched_date"] == AVAILABLE_TO


def test_sync_failure_keeps_progress_and_logs_reason(jq_db, jq_env):
    jq_env.http.responses["2026-09-22"] = _FakeResponse(status_code=429)
    summary = _sync(jq_env, max_days=5)
    assert summary["status"] == "failed"
    assert "429" in summary["reason"]
    assert _progress(jq_db)["backfill_next_date"] == date(2026, 9, 22)
    failed = [e for e in jq_env.events
              if e["event"] == "jquants_fins.failed"]
    assert failed and failed[0]["severity"] == "ERROR"
    assert "429" in failed[0]["attributes"]["reason"]
    _assert_no_key_leak(jq_env, summary)
    # 次回は失敗した日から再開できる
    jq_env.http.responses["2026-09-22"] = _FakeResponse(
        payload={"data": []})
    jq_env.http.requests.clear()
    assert _sync(jq_env, max_days=1)["status"] == "ok"
    assert jq_env.http.requested_dates() == ["2026-09-22"]


def test_sync_skips_without_key_or_db_url(jq_env):
    summary = _sync(jq_env, api_key="")
    assert summary["status"] == "skipped"
    assert "JQUANTS_API_KEY" in summary["reason"]
    assert jq_env.http.requests == []
    summary = _sync(jq_env, db=None)
    assert summary["status"] == "skipped"
    assert "ANALYSIS_DATABASE_URL" in summary["reason"]


def test_sync_store_is_idempotent_and_keeps_corrections(jq_db, jq_env):
    day = "2026-09-23"
    jq_env.http.responses[day] = _FakeResponse(payload={"data": [
        _row(disc_no="A1", disc_date=day),
        _row(disc_no="A1R", disc_date=day, FSales="5100000000")]})
    _sync(jq_env, max_days=1)
    # 同じ開示を再取得しても重複せず、内容は更新される
    jq_env.http.responses[day] = _FakeResponse(payload={"data": [
        _row(disc_no="A1", disc_date=day, FSales="5200000000")]})
    jq_db.execute(
        "UPDATE jquants_fetch_progress SET latest_fetched_date = %s,"
        " backfill_next_date = %s", (date(2026, 9, 22), date(2024, 1, 1)))
    jq_db.commit()
    _sync(jq_env, max_days=2)
    rows = _stored(jq_db)
    assert [r["disc_no"] for r in rows] == ["A1", "A1R"]  # 修正開示も残る
    assert rows[0]["f_sales"] == Decimal("5200000000")


def test_sync_follows_pagination_and_sleeps_between_requests(
        jq_db, jq_env):
    day = "2026-09-23"
    jq_env.http.responses[day] = [
        _FakeResponse(payload={"data": [_row(disc_no="A1", disc_date=day)],
                               "pagination_key": "next-1"}),
        _FakeResponse(payload={"data": [_row(disc_no="A2", disc_date=day)]}),
    ]
    summary = _sync(jq_env, max_days=1, interval_seconds=2.0)
    assert summary["status"] == "ok"
    assert summary["stored_rows"] == 2
    assert jq_env.http.requests[1]["params"].get(
        "pagination_key") == "next-1"
    assert jq_env.sleeps == [2.0]  # リクエスト間だけ空け、最後の後は空けない


def test_default_interval_is_half_the_rate_limit():
    from app.jquants_fins import DEFAULT_INTERVAL_SECONDS
    # 専用枠60回/分の半分程度 = 30回/分 = 2秒間隔
    assert DEFAULT_INTERVAL_SECONDS == 2.0


# ------------------------------------------------------------ 最新予想

def _insert(conn, **kwargs):
    from app.jquants_fins import parse_fins_payload, store_rows
    store_rows(conn, parse_fins_payload({"data": [_row(**kwargs)]}))
    conn.commit()


def test_latest_forecast_picks_newest_disclosure(jq_db):
    from app.jquants_fins import latest_forecast
    _insert(jq_db, disc_no="OLD", disc_date="2026-05-15",
            FSales="4000000000")
    _insert(jq_db, disc_no="NEW", disc_date="2026-07-31")
    _insert(jq_db, disc_no="OTHER", code="130A0", disc_date="2026-08-01")
    row = latest_forecast(jq_db, "9999")
    assert row["disc_no"] == "NEW"
    # 5桁・小文字でも引ける
    assert latest_forecast(jq_db, "99990")["disc_no"] == "NEW"
    assert latest_forecast(jq_db, "0000") is None


def test_latest_forecast_merges_newer_dividend_revision(jq_db):
    from app.jquants_fins import format_forecast_text, latest_forecast
    _insert(jq_db, disc_no="EARN", disc_date="2026-07-31")
    # 配当だけの修正開示が新しい場合は配当予想だけそちらを正とする
    _insert(jq_db, disc_no="DIV", disc_date="2026-08-20",
            FSales="", FOP="", FNP="", FEPS="", FDivAnn="60", FDivFY="30")
    row = latest_forecast(jq_db, "9999")
    assert row["disc_no"] == "EARN"
    assert row["f_div_ann"] == Decimal("60")
    text = format_forecast_text(row)
    assert "2026-08-20" in text  # 配当予想の開示日も明示する


def _insert_next_year_earnings(conn):
    # 本決算（2026-05-15）: 翌期 2026-04-01〜2027-03-31 の業績予想と
    # 同期間の配当予想55円。当期（〜2026-03-31）の予想列は空。
    _insert(conn, disc_no="EARN", disc_date="2026-05-15",
            CurFYSt="2025-04-01", CurFYEn="2026-03-31",
            NxtFYSt="2026-04-01", NxtFYEn="2027-03-31",
            FSales="", FOP="", FNP="", FEPS="",
            FDivAnn="", FDivFY="",
            NxFSales="6000000000", NxFDivAnn="55", NxFDivFY="27")


def test_latest_forecast_merges_dividend_by_fiscal_period(jq_db):
    from app.jquants_fins import format_forecast_text, latest_forecast
    _insert_next_year_earnings(jq_db)
    # 配当修正のみ（2026-08-20）: 対象期間は当期として
    # 2026-04-01〜2027-03-31（業績予想側では翌期に当たる）。
    _insert(jq_db, disc_no="DIV", disc_date="2026-08-20",
            CurFYSt="2026-04-01", CurFYEn="2027-03-31",
            FSales="", FOP="", FNP="", FEPS="",
            FDivAnn="60", FDivFY="30")
    row = latest_forecast(jq_db, "9999")
    assert row["disc_no"] == "EARN"
    assert row["nx_f_div_ann"] == Decimal("60")
    text = format_forecast_text(row)
    assert "年間配当予想: 60円" in text
    assert "2026-08-20" in text  # 配当予想の開示日


def test_latest_forecast_ignores_dividend_for_other_period(jq_db):
    from app.jquants_fins import format_forecast_text, latest_forecast
    _insert_next_year_earnings(jq_db)
    # 期間違い（翌々期）の配当修正は表示中の期間へ混ぜない。
    _insert(jq_db, disc_no="DIV", disc_date="2026-08-20",
            CurFYSt="2027-04-01", CurFYEn="2028-03-31",
            FSales="", FOP="", FNP="", FEPS="",
            FDivAnn="99", FDivFY="49")
    row = latest_forecast(jq_db, "9999")
    assert row["nx_f_div_ann"] == Decimal("55")
    assert row["dividend_disc_date"] == date(2026, 5, 15)
    text = format_forecast_text(row)
    assert "年間配当予想: 55円" in text
    assert "99円" not in text


def test_latest_forecast_dividend_merge_without_period_dates(jq_db):
    # 業績予想側に期間の日付が無い開示では対応付けできないため、
    # 従来どおり同じ側（当期）の配当列だけを新しい開示から取る。
    from app.jquants_fins import latest_forecast
    _insert(jq_db, disc_no="EARN", disc_date="2026-07-31",
            CurFYSt="", CurFYEn="")
    _insert(jq_db, disc_no="DIV", disc_date="2026-08-20",
            FSales="", FOP="", FNP="", FEPS="",
            FDivAnn="60", FDivFY="30")
    row = latest_forecast(jq_db, "9999")
    assert row["f_div_ann"] == Decimal("60")
    # 同じ側に値が無い新しい配当開示では差し替えない。
    _insert(jq_db, disc_no="EARN2", code="130A0", disc_date="2026-07-31",
            CurFYSt="", CurFYEn="")
    _insert(jq_db, disc_no="DIV2", code="130A0", disc_date="2026-08-20",
            FSales="", FOP="", FNP="", FEPS="",
            FDivAnn="", FDivFY="", NxFDivAnn="99", NxFDivFY="49")
    row = latest_forecast(jq_db, "130A")
    assert row["f_div_ann"] == Decimal("50")
    assert row["dividend_disc_date"] == date(2026, 7, 31)


# ------------------------------------------------------------ 常駐ループ

def test_jquants_loop_survives_failure_and_paces_by_state(jq_env,
                                                          monkeypatch):
    from app import jquants_fetch
    from app.timezones import JST
    summaries = [
        {"status": "ok", "backfill_remaining_days": 10},
        {"status": "failed", "backfill_remaining_days": 10,
         "reason": "HTTP 429"},
        {"status": "ok", "backfill_remaining_days": 0},
    ]
    calls = []

    async def fake_sync(**kwargs):
        calls.append(kwargs)
        return summaries.pop(0)

    monkeypatch.setattr(jquants_fetch, "sync_jquants_fins", fake_sync)
    asyncio.run(jquants_fetch.jquants_loop(
        sleep=jq_env.sleep,
        now_fn=lambda: datetime(2026, 12, 16, 12, 0, tzinfo=JST),
        max_cycles=3))
    assert len(calls) == 3
    # 初回埋めの途中は短い間隔、失敗時は長めに空け、完了後は翌01:00まで
    assert jq_env.sleeps[0] <= 60
    assert jq_env.sleeps[1] >= 600
    assert jq_env.sleeps[2] == 13 * 3600


def test_analysis_index_supervisor_isolates_task_failures(monkeypatch):
    from app import analysis_index
    events = []
    monkeypatch.setattr(
        analysis_index, "emit_event",
        lambda event, severity="INFO", **attrs: events.append(
            (event, severity, attrs)))
    edinet_calls = []
    jquants_done = []

    async def flaky_edinet():
        edinet_calls.append(1)
        if len(edinet_calls) == 1:
            raise RuntimeError("edinet boom")
        return None

    async def jquants():
        jquants_done.append(1)
        return None

    master_done = []

    async def jquants_master():
        master_done.append(1)
        return None

    daily_done = []

    async def jquants_daily_bars():
        daily_done.append(1)
        return None

    async def no_sleep(seconds):
        return None

    asyncio.run(analysis_index.serve(
        edinet_serve=flaky_edinet, jquants_loop=jquants,
        jquants_master_loop=jquants_master,
        jquants_daily_bars_loop=jquants_daily_bars, sleep=no_sleep))
    # EDINET側の失敗でJ-Quants側を落とさず、失敗した側は再起動する
    assert len(edinet_calls) == 2
    assert jquants_done == [1]
    assert master_done == [1]
    assert daily_done == [1]
    assert any(e[0] == "analysis_index.task_failed" for e in events)
    assert "edinet boom" not in str(events)  # 例外文字列は出さない


def test_analysis_index_main_sync_jquants_exit_codes(monkeypatch):
    from app import analysis_index

    async def ok_sync(**kwargs):
        return {"status": "ok"}

    monkeypatch.setattr(analysis_index, "sync_jquants_fins", ok_sync)
    assert analysis_index.main(["sync-jquants"]) == 0

    async def failed_sync(**kwargs):
        return {"status": "failed", "reason": "x"}

    monkeypatch.setattr(analysis_index, "sync_jquants_fins", failed_sync)
    assert analysis_index.main(["sync-jquants"]) == 1


# ------------------------------------------------------------ web側読み取り

def test_fetch_latest_forecast_unavailable_without_env(monkeypatch):
    from app.core.ai_jquants_forecast import fetch_latest_forecast
    monkeypatch.delenv("ANALYSIS_DATABASE_URL", raising=False)
    result = fetch_latest_forecast("9999")
    assert result["status"] == "unavailable"
    assert "不足" in result["text"]


def test_fetch_latest_forecast_reads_analysis_db(jq_db, monkeypatch):
    from app.core.ai_jquants_forecast import fetch_latest_forecast
    _insert(jq_db, disc_no="NEW", disc_date="2026-07-31")
    monkeypatch.setenv("ANALYSIS_DATABASE_URL", _analysis_test_db_url())
    result = fetch_latest_forecast("9999")
    assert result["status"] == "ok"
    assert "予想" in result["text"] and "2026-07-31" in result["text"]
    assert "12週間" in result["text"]
    # 未蓄積の銘柄は不足として明示し、例外にしない
    result = fetch_latest_forecast("0000")
    assert result["status"] == "no_data"
    assert "不足" in result["text"]


def test_fetch_latest_forecast_unreachable_db_hides_password(monkeypatch):
    from app.core.ai_jquants_forecast import fetch_latest_forecast
    monkeypatch.setenv(
        "ANALYSIS_DATABASE_URL",
        "postgresql://stock:secret-password@127.0.0.1:1/stock_analysis")
    result = fetch_latest_forecast("9999")
    assert result["status"] == "unavailable"
    assert "secret-password" not in str(result)


# ------------------------------------------------------------ 文脈への追加

def _jgb_ok():
    return {"yield_percent": 1.234, "reference_date": date(2026, 12, 10),
            "source_url": "https://example.test/jgb"}


def _edinet_ok(code):
    return {"status": "ok", "stock_code": code, "text": "EDINET本文"}


def test_append_context_values_adds_jquants_forecast():
    from app.core.ai_context import append_context_values
    calls = []

    def jquants(code):
        calls.append(code)
        return {"status": "ok", "text": "会社予想（開示日: 2026-07-31）"}

    ctx = append_context_values(
        "基本文脈", "9999", jgb_fetcher=_jgb_ok,
        edinet_fetcher=_edinet_ok, jquants_fetcher=jquants)
    assert calls == ["9999"]
    assert "業績予想" in ctx and "J-Quants" in ctx
    assert "会社予想（開示日: 2026-07-31）" in ctx
    assert "EDINET本文" in ctx


def test_append_context_values_jquants_failure_marks_missing():
    from app.core.ai_context import append_context_values

    def boom(code):
        raise RuntimeError("接続できません")

    ctx = append_context_values(
        "基本文脈", "9999", jgb_fetcher=_jgb_ok,
        edinet_fetcher=_edinet_ok, jquants_fetcher=boom)
    assert "業績予想" in ctx and "不足" in ctx and "推測" in ctx
    assert "EDINET本文" in ctx  # 片方の失敗でもう片方を捨てない


def test_append_context_values_jquants_no_data_marks_missing():
    from app.core.ai_context import append_context_values

    def no_data(code):
        return {"status": "no_data",
                "text": "業績予想は未蓄積です。この情報は不足として明示し、"
                        "推測で補わないでください。",
                "reason": "未蓄積"}

    ctx = append_context_values(
        "基本文脈", "9999", jgb_fetcher=_jgb_ok,
        edinet_fetcher=_edinet_ok, jquants_fetcher=no_data)
    assert "未蓄積" in ctx and "不足" in ctx


# ------------------------------------------------------------ compose／文書

def _compose_section(name):
    text = (REPO_ROOT / "docker-compose.yml").read_text(encoding="utf-8")
    lines = text.splitlines()
    section, inside = [], False
    for line in lines:
        if line == f"  {name}:":
            inside = True
            continue
        if inside:
            if line and not line.startswith("    "):
                break
            section.append(line)
    return "\n".join(section)


def test_compose_analysis_index_service():
    section = _compose_section("analysis-index")
    assert section, "docker-compose.yml に analysis-index がありません"
    assert "app.analysis_index" in section and "serve" in section
    assert "EDINET_API_KEY" in section
    assert "JQUANTS_API_KEY" in section
    assert "ANALYSIS_DATABASE_URL" in section
    assert "stock_analysis" in section
    assert "mem_limit" in section and "restart: unless-stopped" in section
    assert "ports:" not in section
    # 旧名のサービスは残さない
    assert not _compose_section("edinet-index")


def test_compose_web_has_no_jquants_key():
    section = _compose_section("web")
    assert "JQUANTS_API_KEY" not in section
    assert "EDINET_API_KEY" not in section
    assert "ANALYSIS_DATABASE_URL" in section


def test_env_example_has_empty_jquants_key():
    lines = [line.strip() for line in
             (REPO_ROOT / ".env.example").read_text(
                 encoding="utf-8").splitlines()
             if line.strip().startswith("JQUANTS_API_KEY")]
    assert lines == ["JQUANTS_API_KEY="]


def test_docs_describe_analysis_index_role_and_rename():
    arch = (REPO_ROOT / "ARCHITECTURE.md").read_text(encoding="utf-8")
    runbook = (REPO_ROOT / "docs" / "runbook.md").read_text(
        encoding="utf-8")
    for text in (arch, runbook):
        assert "analysis-index" in text
        assert "edinet-index" not in text
    assert "解析データの取得と蓄積" in arch
    assert "JQUANTS_API_KEY" in runbook
    setup = runbook.split("### 初回セットアップ時のみ", 1)[1]
    setup = setup.split("\n## ", 1)[0]
    assert "JQUANTS_API_KEY" in setup
    # 将来夜間バッチも寄せる方向を記録し、今回は移さない
    assert "夜間バッチ" in arch


def test_adr_records_jquants_and_rename_decision():
    adr_dir = REPO_ROOT / "docs" / "adr"
    candidates = sorted(adr_dir.glob("016-*.md"))
    assert candidates, "docs/adr/016-*.md がありません"
    text = candidates[0].read_text(encoding="utf-8")
    assert "status: Accepted" in text
    for keyword in ("J-Quants", "analysis-index", "12週間",
                    "解析データの取得と蓄積"):
        assert keyword in text, f"ADRに「{keyword}」がありません"
    readme = (adr_dir / "README.md").read_text(encoding="utf-8")
    assert candidates[0].name in readme


def test_analysis_index_imports_without_main_database_url():
    env = {
        "PATH": os.environ.get("PATH", ""),
        "EDINET_API_KEY": "dummy",
        "JQUANTS_API_KEY": TEST_KEY,
        "ANALYSIS_DATABASE_URL":
            "postgresql://stock:dummy@127.0.0.1:1/stock_analysis",
    }
    result = subprocess.run(
        [sys.executable, "-c",
         "import app.analysis_index; print('ok')"],
        cwd=WEB_DIR, env=env, capture_output=True, text=True, timeout=60)
    assert result.returncode == 0, result.stderr
    assert "ok" in result.stdout
    assert TEST_KEY not in result.stdout + result.stderr


def test_analysis_index_main_serve(monkeypatch):
    from app import analysis_index
    called = []

    async def fake_serve():
        called.append(1)

    monkeypatch.setattr(analysis_index, "serve", fake_serve)
    assert analysis_index.main(["serve"]) == 0
    assert called == [1]


def test_fetch_latest_forecast_survives_close_failure(jq_db):
    from app.core.ai_jquants_forecast import fetch_latest_forecast
    _insert(jq_db, disc_no="NEW", disc_date="2026-07-31")

    class _BadClose:
        def __init__(self, conn):
            self._conn = conn

        def execute(self, *args, **kwargs):
            return self._conn.execute(*args, **kwargs)

        def close(self):
            raise RuntimeError("close failed")

    result = fetch_latest_forecast(
        "9999", db=lambda: _BadClose(_db_factory()))
    assert result["status"] == "ok"
