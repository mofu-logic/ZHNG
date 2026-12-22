"""Issue #542: J-Quants日足株価を全銘柄で蓄積する。

仕様（2026-12-19、ろじさん決定）:
- analysis-indexの常駐ループに日足取得タスクを相乗りさせ、既存の
  財務サマリー取得と同じ型（日付単位・進捗保存・日ごとコミット・
  失敗隔離・アドバイザリロック）で取得する。APIキーは
  analysis-indexだけが持ち、webは読み取りのみ。
- GET /v2/equities/bars/daily を日付指定で全銘柄分取る（銘柄で
  絞らない）。無料枠は過去2年・12週間遅延。初回は境界日
  （当日の12週間前）から2年分を新しい日からさかのぼって埋め、
  差分は毎日01:00に境界日の1日分を取る。
- レート制限はプラン枠5回/分で、銘柄マスタ取得と同じ枠を
  分け合う（財務サマリーは専用枠60回/分で別）。13秒程度の間隔を
  共有のレートリミッタで守り、マスタ取得と競合しない形にする。
- 保存は解析用DB（stock_analysis）の別テーブル
  （jquants_daily_bars、進捗は jquants_daily_bars_progress）。
  調整前の終値と調整係数（後から変わらない値）を正として保存し、
  調整後終値は保存せず計算で出す。payload（jsonb）は持たない。
  保存列は少なくとも日付・コード・調整前終値・調整係数・出来高・
  売買代金を含み、四本値まで持つかは実装時に決めてよい。
- 文脈供給（利回り系列）は範囲外。ADR 016の位置づけ更新と
  docs/data-sources.md への追随を含む。

実ネットワーク・実時刻には依存しない（httpxはフェイク、
today/sleep/now_fn注入）。
"""
import asyncio
from datetime import date, datetime
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace

import httpx
import psycopg
import pytest
from psycopg.conninfo import conninfo_to_dict, make_conninfo
from psycopg.rows import dict_row

from conftest import DB_AVAILABLE, TEST_DB_URL, scratch_db_url

REPO_ROOT = Path(__file__).resolve().parent.parent
TEST_KEY = "dummy"
TODAY = date(2026, 12, 19)
BOUNDARY = date(2026, 9, 26)  # TODAY の84日（12週間）前
BACKFILL_FROM = date(2024, 9, 26)  # BOUNDARY の2年前


def _bar(bar_date="2026-09-26", code="99990", **overrides):
    """日足1行（公式仕様の項目名。数値はnumber、調整係数はAdjFactor）。"""
    row = {
        "Date": bar_date, "Code": code,
        "O": 990, "H": 1010, "L": 980, "C": 1000,
        "UL": "0", "LL": "0", "Vo": 123400, "Va": 123400000,
        "AdjFactor": 1, "AdjO": 990, "AdjH": 1010, "AdjL": 980,
        "AdjC": 1000, "AdjVo": 123400,
    }
    row.update(overrides)
    return row


# ------------------------------------------------------------ 純粋関数

def test_parse_daily_bars_payload_normalizes_code_and_numbers():
    from app.jquants_daily_bars import parse_daily_bars_payload
    rows = parse_daily_bars_payload({"data": [
        _bar(),
        # 数値文字列も受け入れ、調整後終値（AdjC）は正にしない
        _bar(code="130A0", C="2500.5", Vo=None, Va="",
             AdjFactor=0.5, AdjC=1250.3),
        # 約定のない日は終値がnullでも行として残す
        _bar(code="88880", O=None, H=None, L=None, C=None,
             Vo=0, Va=0, AdjC=None),
    ]})
    assert rows[0]["bar_date"] == BOUNDARY
    assert rows[0]["code"] == "99990"
    assert rows[0]["stock_code"] == "9999"
    assert rows[0]["close"] == Decimal("1000")
    assert rows[0]["adj_factor"] == Decimal("1")
    assert rows[0]["volume"] == Decimal("123400")
    assert rows[0]["turnover_value"] == Decimal("123400000")
    assert rows[1]["stock_code"] == "130A"
    assert rows[1]["close"] == Decimal("2500.5")
    assert rows[1]["adj_factor"] == Decimal("0.5")
    assert rows[1]["volume"] is None
    assert rows[1]["turnover_value"] is None
    assert rows[2]["close"] is None
    for row in rows:
        # payloadは持たず、調整後終値も保存対象にしない（計算で出す）
        assert "payload" not in row
        assert "adj_close" not in row
        assert "adjusted_close" not in row


def test_parse_daily_bars_payload_empty_day_is_empty_list():
    from app.jquants_daily_bars import parse_daily_bars_payload
    # 休場日は空で返る前提。進捗を進めるためエラーにしない
    assert parse_daily_bars_payload({"data": []}) == []


@pytest.mark.parametrize("payload", [
    [], {}, {"data": {}}, {"data": [{"Date": "2026-09-26"}]},
    {"data": [{"Code": "99990"}]},
    {"data": [_bar(bar_date="2026/09/26")]},
    {"data": [_bar(C="abc")]},
    {"data": [_bar(Vo="abc")]},
    {"data": [_bar(Va="abc")]},
    {"data": [_bar(AdjFactor="abc")]},
    {"data": [_bar(C=float("nan"))]},
    {"data": [_bar(AdjFactor=float("inf"))]},
])
def test_parse_daily_bars_payload_rejects_invalid(payload):
    from app.jquants_daily_bars import parse_daily_bars_payload
    with pytest.raises(ValueError):
        parse_daily_bars_payload(payload)


def test_default_interval_fits_five_requests_per_minute():
    from app.jquants_daily_bars import DEFAULT_INTERVAL_SECONDS
    # プラン枠5回/分（12秒間隔ちょうどは滑走窓で溢れるため13秒程度）
    assert 12.0 < DEFAULT_INTERVAL_SECONDS <= 15.0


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
    """httpx の差し替え。日付ごとの応答を返す。"""

    def __init__(self):
        self.responses = {}   # date str -> _FakeResponse | Exception | list
        self.requests = []    # {"url", "params", "headers"}
        self.on_request = None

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
                if fake.on_request is not None:
                    fake.on_request()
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
    http = _FakeJQuantsHttp()
    events = []
    sleeps = []

    async def fake_sleep(seconds):
        sleeps.append(seconds)

    try:
        from app import jquants_daily_bars_fetch
    except ImportError:
        # 実装前はテスト本体の import で失敗させる（赤の理由を保つ）
        jquants_daily_bars_fetch = None
    if jquants_daily_bars_fetch is not None:
        monkeypatch.setattr(
            jquants_daily_bars_fetch, "httpx", http.namespace())
        monkeypatch.setattr(
            jquants_daily_bars_fetch, "emit_event",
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
    # スキーマ作成は取得側の仕事。テスト側では前回の残りを落とすだけ
    conn.execute(
        "DROP TABLE IF EXISTS jquants_daily_bars,"
        " jquants_daily_bars_progress, jquants_equities_master")
    conn.commit()
    yield conn
    conn.close()


def _db_factory():
    return psycopg.connect(_analysis_test_db_url(), row_factory=dict_row)


def _progress(conn):
    conn.commit()
    return conn.execute(
        "SELECT * FROM jquants_daily_bars_progress WHERE id = 1"
    ).fetchone()


def _stored(conn):
    conn.commit()
    return conn.execute(
        "SELECT * FROM jquants_daily_bars ORDER BY bar_date, code"
    ).fetchall()


def _seed_progress(conn, latest, backfill_next, backfill_from=BACKFILL_FROM):
    conn.execute(
        "CREATE TABLE IF NOT EXISTS jquants_daily_bars_progress ("
        " id integer PRIMARY KEY,"
        " latest_fetched_date date,"
        " backfill_next_date date,"
        " backfill_from_date date,"
        " updated_at timestamptz)")
    conn.execute(
        "INSERT INTO jquants_daily_bars_progress"
        "(id, latest_fetched_date, backfill_next_date, backfill_from_date)"
        " VALUES (1, %s, %s, %s)"
        " ON CONFLICT(id) DO UPDATE SET"
        " latest_fetched_date = EXCLUDED.latest_fetched_date,"
        " backfill_next_date = EXCLUDED.backfill_next_date,"
        " backfill_from_date = EXCLUDED.backfill_from_date",
        (latest, backfill_next, backfill_from))
    conn.commit()


def _sync(env, **kwargs):
    from app.jquants_daily_bars_fetch import sync_jquants_daily_bars
    kwargs.setdefault("db", _db_factory)
    kwargs.setdefault("api_key", TEST_KEY)
    kwargs.setdefault("today", TODAY)
    kwargs.setdefault("interval_seconds", 0)
    kwargs.setdefault("sleep", env.sleep)
    return asyncio.run(sync_jquants_daily_bars(**kwargs))


def _assert_no_key_leak(env, *texts):
    for text in texts:
        assert TEST_KEY not in str(text)
    assert TEST_KEY not in str(env.events)


# ------------------------------------------------------------ スキーマ・保存

def test_schema_has_required_columns_without_payload(jq_db):
    from app.jquants_daily_bars import (
        ensure_daily_bars_schema, parse_daily_bars_payload,
        store_daily_bars_rows)
    ensure_daily_bars_schema(jq_db)
    ensure_daily_bars_schema(jq_db)  # 冪等に呼べる
    jq_db.commit()
    columns = {r["column_name"] for r in jq_db.execute(
        "SELECT column_name FROM information_schema.columns"
        " WHERE table_name = 'jquants_daily_bars'").fetchall()}
    # 少なくともこの範囲は保存する（四本値等は実装時に決めてよい）
    assert {"bar_date", "code", "stock_code", "close", "adj_factor",
            "volume", "turnover_value"} <= columns
    assert "payload" not in columns
    # 調整後終値は保存せず、調整前終値と調整係数から計算で出す
    assert not ({"adj_close", "adjusted_close"} & columns)
    rows = parse_daily_bars_payload({"data": [_bar()]})
    store_daily_bars_rows(jq_db, rows)
    store_daily_bars_rows(jq_db, rows)  # 同じ日・銘柄は重複しない
    jq_db.commit()
    stored = _stored(jq_db)
    assert len(stored) == 1
    assert stored[0]["bar_date"] == BOUNDARY
    assert stored[0]["stock_code"] == "9999"
    assert stored[0]["close"] == Decimal("1000")
    assert stored[0]["adj_factor"] == Decimal("1")
    assert stored[0]["volume"] == Decimal("123400")
    assert stored[0]["turnover_value"] == Decimal("123400000")


# ------------------------------------------------------------ 取得・蓄積

def test_first_sync_backfills_from_newest_available_date(jq_db, jq_env):
    jq_env.http.responses["2026-09-26"] = _FakeResponse(payload={"data": [
        _bar(), _bar(code="130A0", C=2500, AdjFactor=0.5, AdjC=1250)]})
    summary = _sync(jq_env, max_days=3)
    assert summary["status"] == "ok"
    # 12週間遅延の境界（2026-09-26）から新しい順にさかのぼる
    assert jq_env.http.requested_dates() == [
        "2026-09-26", "2026-09-25", "2026-09-24"]
    assert summary["fetched_days"] == 3
    assert summary["stored_rows"] == 2
    assert summary["backfill_remaining_days"] == (
        date(2026, 9, 23) - BACKFILL_FROM).days + 1
    progress = _progress(jq_db)
    assert progress["latest_fetched_date"] == BOUNDARY
    assert progress["backfill_next_date"] == date(2026, 9, 23)
    assert progress["backfill_from_date"] == BACKFILL_FROM
    # 全銘柄分を保存する（登録銘柄で絞らない）
    stored = _stored(jq_db)
    assert {r["stock_code"] for r in stored} == {"9999", "130A"}
    by_code = {r["stock_code"]: r for r in stored}
    # 調整前終値と調整係数が正（AdjC=1250 ではなく C=2500）
    assert by_code["130A"]["close"] == Decimal("2500")
    assert by_code["130A"]["adj_factor"] == Decimal("0.5")
    # 日付指定のみで全銘柄を取り、認証は x-api-key ヘッダー
    first = jq_env.http.requests[0]
    assert first["url"].endswith("/v2/equities/bars/daily")
    assert first["params"] == {"date": "2026-09-26"}
    assert first["headers"].get("x-api-key") == TEST_KEY
    assert TEST_KEY not in first["url"]
    _assert_no_key_leak(jq_env, summary)


def test_sync_resumes_backfill_from_progress(jq_db, jq_env):
    _sync(jq_env, max_days=3)
    jq_env.http.requests.clear()
    summary = _sync(jq_env, max_days=2)
    assert summary["status"] == "ok"
    # 取得済みの日を取り直さず、進捗の続きから再開する
    assert jq_env.http.requested_dates() == ["2026-09-23", "2026-09-22"]
    assert _progress(jq_db)["backfill_next_date"] == date(2026, 9, 21)


def test_sync_forward_diff_only_boundary_day(jq_db, jq_env):
    # 初回埋め完了済みで境界まで取得済みなら差分はない
    _seed_progress(jq_db, BOUNDARY, date(2024, 9, 25))
    summary = _sync(jq_env)
    assert summary["status"] == "ok"
    assert summary["fetched_days"] == 0
    assert jq_env.http.requests == []
    # 翌日は新しい境界日の1日分だけ取る
    summary = _sync(jq_env, today=date(2026, 12, 20))
    assert summary["status"] == "ok"
    assert jq_env.http.requested_dates() == ["2026-09-27"]
    assert _progress(jq_db)["latest_fetched_date"] == date(2026, 9, 27)


def test_sync_forward_diff_catches_up_to_boundary(jq_db, jq_env):
    # 数日止まっていた場合は未取得分を境界まで順に埋める
    _seed_progress(jq_db, date(2026, 9, 23), date(2024, 9, 25))
    summary = _sync(jq_env)
    assert summary["status"] == "ok"
    assert jq_env.http.requested_dates() == [
        "2026-09-24", "2026-09-25", "2026-09-26"]
    assert summary["backfill_remaining_days"] == 0
    assert _progress(jq_db)["latest_fetched_date"] == BOUNDARY


def test_backfill_stops_at_two_years_ago(jq_db, jq_env):
    _seed_progress(jq_db, BOUNDARY, date(2024, 9, 27))
    summary = _sync(jq_env, max_days=10)
    assert summary["status"] == "ok"
    # 2年前の境界日までで止まり、それより古くは取りに行かない
    assert jq_env.http.requested_dates() == ["2024-09-27", "2024-09-26"]
    assert summary["backfill_remaining_days"] == 0
    jq_env.http.requests.clear()
    assert _sync(jq_env)["status"] == "ok"
    assert jq_env.http.requests == []


# ------------------------------------------------- 取得範囲のスライド（#645）

def test_backfill_all_out_of_window_completes_without_fetching(
        jq_db, jq_env):
    # 開始時は範囲内だった残りが、回している間に取得範囲外へ出た場合。
    # today=2026-12-22 の境界は2026-09-29、最古日は2024-09-29。
    # 残り2024-09-26・27は範囲外で、要求するとHTTP 400になる。
    _seed_progress(jq_db, date(2026, 9, 29), date(2024, 9, 27))
    jq_env.http.responses["2024-09-27"] = _FakeResponse(status_code=400)
    jq_env.http.responses["2024-09-26"] = _FakeResponse(status_code=400)
    summary = _sync(jq_env, today=date(2026, 12, 22))
    assert summary["status"] == "ok"
    assert summary["fetched_days"] == 0
    assert summary["backfill_remaining_days"] == 0
    # 範囲外の日付は要求しない（400の再試行を繰り返さない）
    assert jq_env.http.requests == []
    progress = _progress(jq_db)
    # 最古日は現在の取得可能範囲へ切り上げて保存され、完了扱いになる
    assert progress["backfill_from_date"] == date(2024, 9, 29)
    assert progress["backfill_next_date"] == date(2024, 9, 27)
    assert progress["latest_fetched_date"] == date(2026, 9, 29)
    # 切り捨ては無言で起きず、切り上げ前後の最古日をログに残す
    clamped = [e for e in jq_env.events
               if e["event"] == "jquants_daily_bars.backfill_clamped"]
    assert len(clamped) == 1
    assert clamped[0]["severity"] == "WARNING"
    assert clamped[0]["attributes"] == {
        "previous_backfill_from_date": "2024-09-26",
        "backfill_from_date": "2024-09-29",
        "backfill_next_date": "2024-09-27"}
    # 翌日は通常の差分取得（新しい境界日の1日分）へ移行する
    summary = _sync(jq_env, today=date(2026, 12, 23))
    assert summary["status"] == "ok"
    assert jq_env.http.requested_dates() == ["2026-09-30"]
    assert summary["backfill_remaining_days"] == 0


def test_backfill_partially_out_of_window_fetches_in_window_only(
        jq_db, jq_env):
    # 残りの一部だけが範囲外になった場合は、範囲内の残りを取得する。
    # 現在の最古日ちょうど（2024-09-29）は取得対象に含める。
    _seed_progress(jq_db, date(2026, 9, 29), date(2024, 10, 1))
    summary = _sync(jq_env, today=date(2026, 12, 22), max_days=10)
    assert summary["status"] == "ok"
    assert jq_env.http.requested_dates() == [
        "2024-10-01", "2024-09-30", "2024-09-29"]
    assert summary["backfill_remaining_days"] == 0
    progress = _progress(jq_db)
    assert progress["backfill_from_date"] == date(2024, 9, 29)
    assert progress["backfill_next_date"] == date(2024, 9, 28)


def test_completed_backfill_progress_is_not_rewritten(jq_db, jq_env):
    # 初回埋め完了済みの進捗は、範囲が進んでも書き換えない
    _seed_progress(jq_db, date(2026, 9, 29), date(2024, 9, 25))
    summary = _sync(jq_env, today=date(2026, 12, 22))
    assert summary["status"] == "ok"
    assert summary["backfill_remaining_days"] == 0
    assert jq_env.http.requests == []
    progress = _progress(jq_db)
    assert progress["backfill_from_date"] == BACKFILL_FROM
    assert progress["backfill_next_date"] == date(2024, 9, 25)


def test_boundary_and_backfill_from_on_leap_day(jq_db, jq_env):
    # 境界が2月29日なら初回埋めの最古日は2年前の2月28日
    summary = _sync(jq_env, today=date(2028, 5, 23), max_days=1)
    assert summary["status"] == "ok"
    assert jq_env.http.requested_dates() == ["2028-02-29"]
    progress = _progress(jq_db)
    assert progress["latest_fetched_date"] == date(2028, 2, 29)
    assert progress["backfill_from_date"] == date(2026, 2, 28)


def test_holiday_empty_day_advances_progress(jq_db, jq_env):
    summary = _sync(jq_env, max_days=2)
    assert summary["status"] == "ok"
    assert summary["fetched_days"] == 2
    assert summary["stored_rows"] == 0
    assert _progress(jq_db)["backfill_next_date"] == date(2026, 9, 24)


@pytest.mark.parametrize("outcome", [
    _FakeResponse(status_code=429),
    _FakeResponse(status_code=500),
    httpx.ConnectError(
        "boom", request=httpx.Request("GET", "https://example.test")),
    _FakeResponse(payload=None),  # JSONではない
    _FakeResponse(payload={"data": [{"Date": "2026-09-25"}]}),
], ids=["http429", "http500", "connect", "bad-json", "bad-payload"])
def test_sync_failure_keeps_progress_and_resumes(jq_db, jq_env, outcome):
    jq_env.http.responses["2026-09-26"] = _FakeResponse(
        payload={"data": [_bar()]})
    jq_env.http.responses["2026-09-25"] = outcome
    summary = _sync(jq_env, max_days=5)
    assert summary["status"] == "failed"
    assert summary["reason"]
    # 失敗した日で止まり、進捗はその日を指したまま（穴を作らない）
    assert _progress(jq_db)["backfill_next_date"] == date(2026, 9, 25)
    # 失敗より前に取れた日は日ごとコミットで残る（失敗隔離）
    assert [r["bar_date"] for r in _stored(jq_db)] == [BOUNDARY]
    failed = [e for e in jq_env.events
              if e["event"] == "jquants_daily_bars.failed"]
    assert failed and failed[0]["severity"] == "ERROR"
    _assert_no_key_leak(jq_env, summary)
    # 次回は失敗した日から再開して先へ進める
    jq_env.http.responses["2026-09-25"] = _FakeResponse(
        payload={"data": [_bar(bar_date="2026-09-25")]})
    jq_env.http.requests.clear()
    assert _sync(jq_env, max_days=2)["status"] == "ok"
    assert jq_env.http.requested_dates() == ["2026-09-25", "2026-09-24"]


def test_sync_date_mismatch_fails_without_advancing_progress(
        jq_db, jq_env):
    # 要求日と違う日付の行だけが返る成功応答を受けても、要求日を
    # 取得済みにしない（進捗が通過すると穴が恒久化するため）
    jq_env.http.responses["2026-09-26"] = _FakeResponse(
        payload={"data": [_bar(bar_date="2026-09-25")]})
    summary = _sync(jq_env, max_days=1)
    assert summary["status"] == "failed"
    assert "2026-09-26" in summary["reason"]
    assert "2026-09-25" in summary["reason"]
    assert summary["fetched_days"] == 0
    assert summary["stored_rows"] == 0
    assert _progress(jq_db) is None
    assert _stored(jq_db) == []
    _assert_no_key_leak(jq_env, summary)
    # 再実行では同じ要求日を取り直す
    jq_env.http.responses["2026-09-26"] = _FakeResponse(
        payload={"data": [_bar()]})
    jq_env.http.requests.clear()
    summary = _sync(jq_env, max_days=1)
    assert summary["status"] == "ok"
    assert jq_env.http.requested_dates() == ["2026-09-26"]
    assert [r["bar_date"] for r in _stored(jq_db)] == [BOUNDARY]
    assert _progress(jq_db)["latest_fetched_date"] == BOUNDARY


def test_sync_date_mismatch_in_later_page_fails_whole_day(
        jq_db, jq_env):
    # pagination の後続ページに日付不一致の行が混ざる場合も、
    # その日全体を失敗として扱い、正しい行も保存しない
    jq_env.http.responses["2026-09-26"] = [
        _FakeResponse(payload={"data": [_bar()],
                               "pagination_key": "next-1"}),
        _FakeResponse(payload={
            "data": [_bar(bar_date="2026-09-25", code="130A0")]}),
    ]
    summary = _sync(jq_env, max_days=1)
    assert summary["status"] == "failed"
    assert summary["fetched_days"] == 0
    assert summary["stored_rows"] == 0
    assert _progress(jq_db) is None
    assert _stored(jq_db) == []
    _assert_no_key_leak(jq_env, summary)


def test_sync_skips_without_key_or_db_url(jq_env):
    summary = _sync(jq_env, api_key="")
    assert summary["status"] == "skipped"
    assert "JQUANTS_API_KEY" in summary["reason"]
    assert jq_env.http.requests == []
    summary = _sync(jq_env, db=None)
    assert summary["status"] == "skipped"
    assert "ANALYSIS_DATABASE_URL" in summary["reason"]
    assert jq_env.http.requests == []


def test_sync_db_failure_is_summary_without_secret(jq_env):
    def broken():
        raise RuntimeError("connect failed secret-password")

    summary = _sync(jq_env, db=broken)
    assert summary["status"] == "failed"
    assert "secret-password" not in str(summary)
    assert "secret-password" not in str(jq_env.events)
    _assert_no_key_leak(jq_env, summary)


def test_sync_refetch_same_day_is_idempotent(jq_db, jq_env):
    jq_env.http.responses["2026-09-26"] = _FakeResponse(
        payload={"data": [_bar()]})
    _sync(jq_env, max_days=1)
    # 進捗を巻き戻して同じ日を取り直しても重複せず内容が更新される
    _seed_progress(jq_db, date(2026, 9, 25), date(2024, 9, 25))
    jq_env.http.responses["2026-09-26"] = _FakeResponse(
        payload={"data": [_bar(C=1100, Vo=200000)]})
    jq_env.http.requests.clear()
    summary = _sync(jq_env)
    assert summary["status"] == "ok"
    assert jq_env.http.requested_dates() == ["2026-09-26"]
    stored = _stored(jq_db)
    assert len(stored) == 1
    assert stored[0]["close"] == Decimal("1100")
    assert stored[0]["volume"] == Decimal("200000")


def test_sync_follows_pagination_and_sleeps_between_requests(
        jq_db, jq_env):
    jq_env.http.responses["2026-09-26"] = [
        _FakeResponse(payload={"data": [_bar()],
                               "pagination_key": "next-1"}),
        _FakeResponse(payload={"data": [_bar(code="130A0")]}),
    ]
    summary = _sync(jq_env, max_days=1, interval_seconds=13.0)
    assert summary["status"] == "ok"
    assert summary["stored_rows"] == 2
    assert jq_env.http.requests[1]["params"].get(
        "pagination_key") == "next-1"
    assert jq_env.sleeps == [13.0]  # リクエスト間だけ空ける


def test_sync_advisory_lock_skips_when_held(jq_db, jq_env):
    from app.jquants_daily_bars_fetch import ADVISORY_LOCK_KEY
    # 財務サマリー（487001）・銘柄マスタ（502001）とは別のキー
    assert ADVISORY_LOCK_KEY not in (487001, 502001)
    locked = jq_db.execute(
        "SELECT pg_try_advisory_lock(%s) AS locked",
        (ADVISORY_LOCK_KEY,)).fetchone()["locked"]
    jq_db.commit()
    assert locked
    try:
        summary = _sync(jq_env, max_days=1)
        assert summary["status"] == "skipped"
        assert jq_env.http.requests == []
    finally:
        jq_db.execute("SELECT pg_advisory_unlock(%s)", (ADVISORY_LOCK_KEY,))
        jq_db.commit()
    # ロックが空けば取得でき、終了後はロックを残さない
    assert _sync(jq_env, max_days=1)["status"] == "ok"
    locked = jq_db.execute(
        "SELECT pg_try_advisory_lock(%s) AS locked",
        (ADVISORY_LOCK_KEY,)).fetchone()["locked"]
    jq_db.commit()
    assert locked
    jq_db.execute("SELECT pg_advisory_unlock(%s)", (ADVISORY_LOCK_KEY,))
    jq_db.commit()


# ------------------------------------------------------------ レート制限の共有

def test_rate_limiter_spaces_requests():
    from app.jquants_daily_bars import DEFAULT_INTERVAL_SECONDS
    from app.jquants_rate_limit import JQuantsRateLimiter
    clock = [0.0]
    sleeps = []

    async def fake_sleep(seconds):
        sleeps.append(seconds)
        clock[0] += seconds

    limiter = JQuantsRateLimiter(
        sleep=fake_sleep, now_fn=lambda: clock[0])
    assert limiter.interval_seconds == DEFAULT_INTERVAL_SECONDS

    async def run():
        await limiter.wait()   # 最初は待たない
        await limiter.wait()   # 直後は間隔分だけ待つ
        clock[0] += 30.0       # 十分空いたら待たない
        await limiter.wait()
        await limiter.wait()

    asyncio.run(run())
    assert sleeps == [DEFAULT_INTERVAL_SECONDS] * 2


def test_rate_limiter_serializes_concurrent_waits():
    from app.jquants_rate_limit import JQuantsRateLimiter
    clock = [0.0]
    sleeps = []

    async def fake_sleep(seconds):
        sleeps.append(seconds)
        clock[0] += seconds

    limiter = JQuantsRateLimiter(
        interval_seconds=13.0, sleep=fake_sleep, now_fn=lambda: clock[0])

    async def run():
        # マスタ取得と日足取得が同時に来ても両方は通らない
        await asyncio.gather(limiter.wait(), limiter.wait())

    asyncio.run(run())
    assert sleeps == [13.0]


class _StubLimiter:
    def __init__(self, order=None):
        self.waits = 0
        self.order = order

    async def wait(self):
        self.waits += 1
        if self.order is not None:
            self.order.append("wait")


def test_daily_bars_sync_waits_on_shared_limiter(jq_db, jq_env):
    jq_env.http.responses["2026-09-26"] = [
        _FakeResponse(payload={"data": [_bar()],
                               "pagination_key": "next-1"}),
        _FakeResponse(payload={"data": [_bar(code="130A0")]}),
    ]
    limiter = _StubLimiter()
    summary = _sync(jq_env, max_days=1, interval_seconds=13.0,
                    rate_limiter=limiter)
    assert summary["status"] == "ok"
    # pagination含め全リクエストが共有リミッタを通る
    assert limiter.waits == 2
    # リミッタが間隔を守るため自前のsleepは重ねない
    assert jq_env.sleeps == []


def test_master_sync_waits_on_shared_limiter(jq_db, jq_env, monkeypatch):
    from app import jquants_master_fetch
    order = []
    jq_env.http.on_request = lambda: order.append("request")
    jq_env.http.responses[None] = _FakeResponse(payload={"data": [{
        "Date": "2026-09-25", "Code": "99990", "CoName": "テスト銘柄",
        "MktNm": "プライム", "S33Nm": "情報・通信業"}]})
    monkeypatch.setattr(
        jquants_master_fetch, "httpx", jq_env.http.namespace())
    limiter = _StubLimiter(order)
    summary = asyncio.run(jquants_master_fetch.sync_jquants_master(
        db=_db_factory, api_key=TEST_KEY, today=TODAY,
        rate_limiter=limiter))
    assert summary["status"] == "ok"
    # リクエストの前に共有リミッタを通る（日足と同じ枠を分け合う）
    assert order == ["wait", "request"]
    # 同日取得済みで省略する場合は枠を消費しない
    summary = asyncio.run(jquants_master_fetch.sync_jquants_master(
        db=_db_factory, api_key=TEST_KEY, today=TODAY,
        rate_limiter=limiter))
    assert summary["status"] == "ok"
    assert order == ["wait", "request"]


# ------------------------------------------------------------ 常駐ループ

def test_daily_bars_loop_survives_failure_and_paces_by_state(
        jq_env, monkeypatch):
    from app import jquants_daily_bars_fetch
    from app.timezones import JST
    summaries = [
        {"status": "ok", "backfill_remaining_days": 10},
        {"status": "failed", "backfill_remaining_days": 10,
         "reason": "HTTP 429"},
        {"status": "skipped", "reason": "未設定"},
        {"status": "ok", "backfill_remaining_days": 0},
    ]
    calls = []

    async def fake_sync(**kwargs):
        calls.append(kwargs)
        return summaries.pop(0)

    monkeypatch.setattr(
        jquants_daily_bars_fetch, "sync_jquants_daily_bars", fake_sync)
    limiter = _StubLimiter()
    asyncio.run(jquants_daily_bars_fetch.jquants_daily_bars_loop(
        sleep=jq_env.sleep,
        now_fn=lambda: datetime(2026, 12, 19, 12, 0, tzinfo=JST),
        max_cycles=4, rate_limiter=limiter))
    assert len(calls) == 4
    assert all(c["today"] == TODAY for c in calls)
    assert all(c["rate_limiter"] is limiter for c in calls)
    # 初回埋めの途中は短い間隔、失敗・スキップ時は長めに空け、
    # 完了後は翌01:00まで（差分は毎日01:00に境界日の1日分）
    assert jq_env.sleeps[0] <= 60
    assert jq_env.sleeps[1] >= 600
    assert jq_env.sleeps[2] >= 600
    assert jq_env.sleeps[3] == 13 * 3600


def test_analysis_index_supervisor_isolates_daily_bars_failure(monkeypatch):
    from app import analysis_index
    events = []
    monkeypatch.setattr(
        analysis_index, "emit_event",
        lambda event, severity="INFO", **attrs: events.append(
            (event, severity, attrs)))
    done = []

    async def ok_task(name):
        done.append(name)

    daily_calls = []

    async def flaky_daily():
        daily_calls.append(1)
        if len(daily_calls) == 1:
            raise RuntimeError("daily boom")
        return None

    async def no_sleep(seconds):
        return None

    asyncio.run(analysis_index.serve(
        edinet_serve=lambda: ok_task("edinet"),
        jquants_loop=lambda: ok_task("jquants"),
        jquants_master_loop=lambda: ok_task("master"),
        jquants_daily_bars_loop=flaky_daily, sleep=no_sleep))
    # 日足側の失敗で他タスクを落とさず、失敗した側は再起動する
    assert sorted(done) == ["edinet", "jquants", "master"]
    assert len(daily_calls) == 2
    assert any(e[0] == "analysis_index.task_failed" for e in events)
    assert "daily boom" not in str(events)  # 例外文字列は出さない


def test_analysis_index_shares_rate_limiter_master_and_daily(monkeypatch):
    from app import analysis_index
    from app.jquants_rate_limit import JQuantsRateLimiter
    captured = {}

    async def fake_master(**kwargs):
        captured["master"] = kwargs

    async def fake_daily(**kwargs):
        captured["daily"] = kwargs

    async def ok_task():
        return None

    async def no_sleep(seconds):
        return None

    monkeypatch.setattr(
        analysis_index, "_jquants_daily_bars_loop", fake_daily)
    monkeypatch.setattr(
        analysis_index, "_jquants_master_loop", fake_master)
    asyncio.run(analysis_index.serve(
        edinet_serve=ok_task, jquants_loop=ok_task, sleep=no_sleep))
    # 銘柄マスタと日足は同じ枠（5回/分）を分け合うため、
    # 同じレートリミッタを共有して競合しない
    limiter = captured["daily"]["rate_limiter"]
    assert isinstance(limiter, JQuantsRateLimiter)
    assert captured["master"]["rate_limiter"] is limiter
    assert 12.0 < limiter.interval_seconds <= 15.0


def test_analysis_index_cli_sync_daily_bars(monkeypatch):
    from app import analysis_index

    async def ok_sync(**kwargs):
        return {"status": "ok"}

    monkeypatch.setattr(
        analysis_index, "sync_jquants_daily_bars", ok_sync)
    assert analysis_index.main(["sync-jquants-daily-bars"]) == 0

    async def failed_sync(**kwargs):
        return {"status": "failed", "reason": "x"}

    monkeypatch.setattr(
        analysis_index, "sync_jquants_daily_bars", failed_sync)
    assert analysis_index.main(["sync-jquants-daily-bars"]) == 1


# ------------------------------------------------------------ 文書

def test_docs_and_adr_describe_daily_bars_accumulation():
    sources = (REPO_ROOT / "docs" / "data-sources.md").read_text(
        encoding="utf-8")
    assert "日足" in sources
    assert "bars/daily" in sources
    # ADR 016への追記でも新ADRでもよいが、位置づけの更新を残す
    adr_dir = REPO_ROOT / "docs" / "adr"
    candidates = [p for p in sorted(adr_dir.glob("*.md"))
                  if "日足" in p.read_text(encoding="utf-8")
                  and "bars/daily" in p.read_text(encoding="utf-8")]
    assert candidates, "日足蓄積を記録したADRがありません"
    readme = (adr_dir / "README.md").read_text(encoding="utf-8")
    assert candidates[0].name in readme
