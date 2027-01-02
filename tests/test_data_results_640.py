"""Issue #640 データ更新画面を各種データ取得結果の表示に作り替える。

仕様（合意済みモック、担当指示で渡された変更仕様）:
- /data 画面は「データ取得結果」の表1つ。列は
  項目／状態／最新データ／最終成功／件数・内容／次回予定。
- 区分「毎日の取得・反映」: EDINET書類一覧、J-Quants財務サマリー、
  J-Quants銘柄マスタ、J-Quants日足、蓄積データの反映、国債金利情報、
  祝日カレンダー。
- 区分「株式相場表」: 東証（手動ダウンロード）、名証日報、福証日報、
  札証日報。
- 区分「常時処理」: EDINET財務系列の抽出。各項目1行。
- 失敗行は赤字で「失敗」と未取得内容（例: 未取得（再試行待ち））が
  分かる。更新ボタンは置かない。
- Yahoo時代の「取得」文言・ヘルプ文言は実態（銘柄名EDINET・
  予想J-Quants・指標EDINET計算）に合わせ整理する。
  画面仕様（docs/screens/data-update.md）も追随する。

データ導出の実態（テスト作成時に調べた記録の所在）:
- EDINET書類一覧: 解析用DB edinet_index_progress
  （last_fetched_date / updated_at）と edinet_documents。
  失敗そのものの記録は無く、進捗が進まないことでしか分からない。
- J-Quants財務サマリー / 日足: 解析用DBの進捗テーブル
  （jquants_fetch_progress / jquants_daily_bars_progress。
  latest_fetched_date は無料枠12週間遅延の境界日まで進む）と
  蓄積テーブル。初回埋めの残りは backfill_next_date /
  backfill_from_date で分かる。失敗記録は無い。
- J-Quants銘柄マスタ: jquants_equities_master
  （as_of_date / fetched_at）。失敗記録は無い。
- 蓄積データの反映: 本体DB fetch_runs（note が batch で始まる
  夜間バッチ。ok_count / ng_count / finished_at）。
  次回予定と鮮度判定は01:00 JST固定（#637）に合わせる。
- 国債金利情報: #638のファイル保存キャッシュがあれば基準日・
  取得日時・10年利回りを正常表示し、次回予定は次の営業日
  9:30頃とする。キャッシュが無い・壊れている場合は記録なしとし、
  正常・成功と出さないこと。
- 祝日カレンダー: 本体DB trading_holidays と
  trading_calendar_state（last_success_date / refresh_failed）。
  更新は年次（最終成功から365日で再取得）。
- 株式相場表: 本体DB quotation_imports（市場ごとの
  success / failed、snap_date、row_count、error）。
  名証・福証・札証は取引日9時以降に前取引日分を自動取得し、
  失敗は次の取引日に再試行する。東証は手動ダウンロード。
- EDINET財務系列の抽出: 解析用DB edinet_financial_jobs
  （pending / running / done / failed）と
  edinet_financial_extractions。

解析用DBへの接続は環境変数 ANALYSIS_DATABASE_URL 経由
（app.analysis_db の既存の入口）とする。本体DBの記録と合わせ、
テストは両DBへ実記録の形でシードして画面の振る舞いだけを見る。
実装の内部名・配置は固定しない。シード日付は実行日（JST）からの
相対日付で置く。鮮度判定は開始予定＋猶予と現在時刻の比較で決まる
ため、鮮度のテストでは画面の現在時刻をスタブで固定し、実行時刻に
よらず同じ結果になるようにする（Issue #814）。
実ネットワークには出ない
（国債CSVへの取得は失敗として差し替える）。

Red の確認（想定）: 現行 /data は取得履歴・日次データ・
最新の取得値の3節と更新ボタンで、データ取得結果の表が無いため
各テストは表・行・文言の不在で失敗する想定。
セットアップ由来のエラーでは失敗しないこと。
"""
import json
import os
import re
from datetime import datetime, time, timedelta
from pathlib import Path

import httpx
import psycopg
import pytest
from bs4 import BeautifulSoup
from psycopg.conninfo import conninfo_to_dict, make_conninfo
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

from app.config import JST
from conftest import TEST_DB_URL, scratch_db_url

REPO_ROOT = Path(__file__).resolve().parent.parent

COLUMNS = ["項目", "状態", "最新データ", "最終成功", "件数・内容", "次回予定"]

DAILY_ITEMS = [
    "EDINET書類一覧",
    "J-Quants財務サマリー",
    "J-Quants銘柄マスタ",
    "J-Quants日足",
    "蓄積データの反映",
    "国債金利情報",
    "祝日カレンダー",
]
QUOTATION_ITEMS = ["東証", "名証日報", "福証日報", "札証日報"]
ALWAYS_ITEMS = ["EDINET財務系列の抽出"]
ALL_ITEMS = DAILY_ITEMS + QUOTATION_ITEMS + ALWAYS_ITEMS
GROUPS = ["毎日の取得・反映", "株式相場表", "常時処理"]

# 無料枠12週間遅延の境界（jquants_fins.DELAY_DAYS = 84）
DELAY_DAYS = 84


def _today():
    return datetime.now(JST).date()


def _now():
    return datetime.now(JST)


def _at(day, hour=1, minute=0):
    return datetime.combine(day, time(hour, minute), tzinfo=JST)


def _freeze_data_page_time(monkeypatch, moment):
    """データ更新画面の現在時刻を moment に固定する。

    鮮度判定（開始予定01:00＋猶予6時間など）は現在時刻で結果が
    変わるため、固定しないと猶予中の時間帯にだけ落ちるテストに
    なる（Issue #814）。conftest.freeze_fetch_time の流儀で、
    画面ハンドラの datetime を差し替える。
    """
    from app.routes.pages import data as data_page

    class FrozenDateTime(datetime):
        @classmethod
        def now(cls, tz=None):
            if tz is None:
                return moment.replace(tzinfo=None)
            return moment.astimezone(tz)

    monkeypatch.setattr(data_page, "datetime", FrozenDateTime)


# ------------------------------------------------------------ HTML helpers

def _soup(client):
    r = client.get("/data")
    assert r.status_code == 200, f"/data が {r.status_code} です"
    return BeautifulSoup(r.text, "html.parser"), r.text


def _results_table(soup):
    tables = soup.find_all("table")
    assert len(tables) == 1, (
        f"表は「データ取得結果」の1つだけのはずが {len(tables)} 個あります")
    return tables[0]


def _cells(row):
    return [c.get_text(" ", strip=True)
            for c in row.find_all(["th", "td"], recursive=False)]


def _item_row(soup, label):
    table = _results_table(soup)
    matches = []
    for row in table.find_all("tr"):
        cells = _cells(row)
        if cells and label in cells[0]:
            matches.append(row)
    assert len(matches) == 1, (
        f"項目「{label}」の行が1行のはずが {len(matches)} 行です")
    return matches[0]


def _item_cells(soup, label):
    cells = _cells(_item_row(soup, label))
    assert len(cells) == len(COLUMNS), (
        f"項目「{label}」の列数が {len(cells)} です: {cells}")
    return dict(zip(COLUMNS, cells))


def _date_variants(day):
    return (day.strftime("%Y/%m/%d"), day.strftime("%Y-%m-%d"),
            day.strftime("%m/%d"))


def _assert_date_in(text, day, what):
    assert any(v in text for v in _date_variants(day)), (
        f"{what} に {day} が含まれていません: {text!r}")


def _assert_count_in(text, count, what):
    assert str(count) in text or f"{count:,}" in text, (
        f"{what} に件数 {count} が含まれていません: {text!r}")


def _assert_normal(cells, label):
    status = cells["状態"]
    assert "失敗" not in status, f"{label} が失敗表示です: {cells}"
    assert any(w in status for w in ("正常", "成功", "完了", "取得済")), (
        f"{label} の状態が正常と分かる表示ではありません: {cells}")


def _assert_not_normal(cells, label):
    status = cells["状態"]
    assert "正常" not in status, (
        f"{label} は記録が無いのに正常と出ています: {cells}")
    assert not re.match(r"^(成功|完了|取得済)", status), (
        f"{label} は記録が無いのに成功と出ています: {cells}")


def _assert_failed_red(soup, label):
    row = _item_row(soup, label)
    cells = _item_cells(soup, label)
    assert "失敗" in cells["状態"], (
        f"{label} の状態が「失敗」ではありません: {cells}")
    classes = set()
    for el in [row, *row.find_all(True)]:
        classes.update(el.get("class") or [])
    styles = " ".join(el.get("style") or "" for el in [row, *row.find_all(True)])
    red = (
        classes & {"neg", "preview-err", "save-error"}
        or any(any(k in c for k in ("fail", "error", "danger", "neg"))
               for c in classes)
        or "#c62f3b" in styles or "color:red" in styles.replace(" ", "")
    )
    assert red, (
        f"{label} の失敗行が赤字ではありません"
        f"（class={sorted(classes)}）: {cells}")
    return cells


# ------------------------------------------------------------ fixtures

@pytest.fixture(autouse=True)
def _no_jgb_network(monkeypatch):
    """国債CSVへの実取得を止める。取得する実装でも失敗として扱われ、
    記録なしの実装でも影響しない。"""
    from app.core import ai_context

    def _raise():
        raise RuntimeError("国債金利情報を取得できませんでした（テスト）")

    monkeypatch.setattr(
        ai_context, "fetch_latest_jgb_10y_yield", _raise, raising=False)
    original_get = httpx.Client.get

    def fake_get(self, url, *args, **kwargs):
        if "mof.go.jp" in str(url):
            raise httpx.ConnectError(
                "network disabled in test",
                request=httpx.Request("GET", str(url)))
        return original_get(self, url, *args, **kwargs)

    monkeypatch.setattr(httpx.Client, "get", fake_get)


ANALYSIS_TABLES = [
    "edinet_documents", "edinet_index_progress",
    "edinet_financial_series", "edinet_financial_extractions",
    "edinet_financial_jobs", "edinet_qualitative_history",
    "jquants_fins_summary", "jquants_fetch_progress",
    "jquants_equities_master",
    "jquants_daily_bars", "jquants_daily_bars_progress",
]


@pytest.fixture()
def analysis(db, monkeypatch):
    """解析用テストDB（本体テストDBとは別DB）を空にして接続を返す。

    画面が読む解析用DBは ANALYSIS_DATABASE_URL で指す。
    """
    base = conninfo_to_dict(TEST_DB_URL).get("dbname") or "stock_test"
    scratch = f"{base}_analysis"
    parts = conninfo_to_dict(TEST_DB_URL)
    parts["dbname"] = "postgres"
    with psycopg.connect(make_conninfo(**parts), autocommit=True) as admin:
        exists = admin.execute(
            "SELECT 1 FROM pg_database WHERE datname = %s",
            (scratch,)).fetchone()
        if not exists:
            admin.execute(f'CREATE DATABASE "{scratch}"')
    url = scratch_db_url(scratch)
    conn = psycopg.connect(url, row_factory=dict_row)
    from app.edinet_documents import ensure_schema
    from app.jquants_daily_bars import ensure_daily_bars_schema
    from app.jquants_master import ensure_master_schema

    ensure_schema(conn)
    ensure_master_schema(conn)
    ensure_daily_bars_schema(conn)
    conn.execute(
        "TRUNCATE " + ", ".join(ANALYSIS_TABLES) + " RESTART IDENTITY CASCADE")
    conn.commit()
    monkeypatch.setenv("ANALYSIS_DATABASE_URL", url)
    yield conn
    conn.close()


# ------------------------------------------------------------ seed helpers

def _seed_edinet_index(conn, last_fetched, updated_at, documents=3):
    conn.execute(
        "INSERT INTO edinet_index_progress(id, last_fetched_date, updated_at)"
        " VALUES (1, %s, %s)",
        (last_fetched, updated_at))
    for i in range(documents):
        conn.execute(
            "INSERT INTO edinet_documents"
            "(doc_id, stock_code, submit_datetime, filer_name)"
            " VALUES (%s, '9999', %s, 'テスト発行者')",
            (f"S100TEST{i}", _at(last_fetched, 15, 0)))
    conn.commit()


def _seed_jquants_fins(conn, latest, updated_at, rows=2,
                       backfill_next=None, backfill_from=None):
    conn.execute(
        "INSERT INTO jquants_fetch_progress"
        "(id, latest_fetched_date, backfill_next_date,"
        " backfill_from_date, updated_at) VALUES (1, %s, %s, %s, %s)",
        (latest, backfill_next, backfill_from, updated_at))
    for i in range(rows):
        conn.execute(
            "INSERT INTO jquants_fins_summary"
            "(disc_no, code, stock_code, disc_date, payload, fetched_at)"
            " VALUES (%s, '99990', '9999', %s, %s, %s)",
            (f"DISC{i}", latest, Jsonb({}), updated_at))
    conn.commit()


def _seed_jquants_master(conn, as_of, fetched_at, rows=4):
    for i in range(rows):
        conn.execute(
            "INSERT INTO jquants_equities_master"
            "(code, stock_code, as_of_date, name, payload, fetched_at)"
            " VALUES (%s, %s, %s, 'テスト銘柄', %s, %s)",
            (f"999{i}0", f"999{i}", as_of, Jsonb({}), fetched_at))
    conn.commit()


def _seed_daily_bars(conn, latest, updated_at, rows=5,
                     backfill_next=None, backfill_from=None):
    conn.execute(
        "INSERT INTO jquants_daily_bars_progress"
        "(id, latest_fetched_date, backfill_next_date,"
        " backfill_from_date, updated_at) VALUES (1, %s, %s, %s, %s)",
        (latest, backfill_next, backfill_from, updated_at))
    for i in range(rows):
        conn.execute(
            "INSERT INTO jquants_daily_bars"
            "(bar_date, code, stock_code, fetched_at)"
            " VALUES (%s, %s, %s, %s)",
            (latest, f"999{i}0", f"999{i}", updated_at))
    conn.commit()


def _seed_fetch_run(conn, finished_at, ok, ng, note="batch"):
    conn.execute(
        "INSERT INTO fetch_runs"
        "(started_at, finished_at, ok_count, ng_count, note,"
        " total_count, done_count) VALUES (%s, %s, %s, %s, %s, %s, %s)",
        (finished_at - timedelta(minutes=5), finished_at, ok, ng, note,
         ok + ng, ok + ng))
    conn.commit()


def _seed_holidays(conn, last_success, refresh_failed, holidays):
    for day, name in holidays:
        conn.execute(
            "INSERT INTO trading_holidays(holiday_date, name)"
            " VALUES (%s, %s)", (day, name))
    conn.execute(
        "INSERT INTO trading_calendar_state"
        "(id, last_success_date, refresh_failed) VALUES (1, %s, %s)",
        (last_success, refresh_failed))
    conn.commit()


def _seed_quotation(conn, market, snap_date, status, row_count,
                    created_at, error=None):
    conn.execute(
        "INSERT INTO quotation_imports"
        "(market, snap_date, status, row_count, no_trade_count,"
        " error, source, created_at)"
        " VALUES (%s, %s, %s, %s, 0, %s, 'test', %s)",
        (market, snap_date, status, row_count, error, created_at))
    conn.commit()


def _seed_extraction_job(conn, code, status, updated_at, reason=None):
    conn.execute(
        "INSERT INTO edinet_financial_jobs"
        "(stock_code, status, reason, requested_at, updated_at)"
        " VALUES (%s, %s, %s, %s, %s)",
        (code, status, reason, updated_at, updated_at))
    conn.commit()


# ------------------------------------------------------------ 1. 表の構成

def test_results_table_structure(client, db, analysis):
    """表1つ、列は仕様どおり、区分と各項目が1行ずつ並ぶ。"""
    soup, _ = _soup(client)
    table = _results_table(soup)
    header = _cells(table.find("tr"))
    assert header == COLUMNS, f"列見出しが仕様と違います: {header}"

    text = soup.get_text(" ", strip=True)
    positions = [text.index(g) for g in GROUPS]
    assert positions == sorted(positions), (
        f"区分の並びが仕様と違います: {GROUPS}")
    item_positions = []
    for label in ALL_ITEMS:
        _item_row(soup, label)  # 各項目ちょうど1行
        item_positions.append(text.index(label))
    assert item_positions == sorted(item_positions), (
        "項目の並びが区分・仕様の順になっていません")
    # 東証は手動ダウンロードであることが項目名から分かる
    assert "手動" in _item_cells(soup, "東証")["項目"]


def test_no_update_button_or_old_sections(client, db, analysis):
    """更新ボタンと旧節（取得履歴/日次データ/最新の取得値）は無い。"""
    soup, page = _soup(client)
    for old in ("取得履歴", "日次データ（直近", "最新の取得値",
                "今すぐ更新"):
        assert old not in page, f"旧表示「{old}」が残っています"
    assert not soup.find("form", attrs={"action": "/fetch"}), (
        "手動取得フォーム（更新ボタン）が残っています")
    labels = [b.get_text(" ", strip=True)
              for b in soup.find_all("button")]
    # 取得ボタンは優待情報取得と保有株のニュース取得（#1035）の2つ
    assert [label for label in labels if label] == \
        ["優待情報を取得する", "保有株のニュースを取得する"], labels


# ------------------------------------------------------------ 2. 記録なし

def test_no_records_not_shown_as_normal(client, db, analysis):
    """記録が無い項目を推測で正常・成功と出さない。日付も出さない。"""
    soup, _ = _soup(client)
    for label in ALL_ITEMS:
        cells = _item_cells(soup, label)
        _assert_not_normal(cells, label)
        for column in ("最新データ", "最終成功"):
            assert not re.search(r"\d{4}/\d{2}/\d{2}|\d{4}-\d{2}-\d{2}",
                                 cells[column]), (
                f"{label} の{column}に記録の無い日付が出ています: {cells}")


def test_analysis_db_unavailable_page_still_shows_main_records(
        client, db, analysis, monkeypatch):
    """解析用DBが読めなくても画面は出て、本体DBの項目は表示され、
    解析用DBの項目は正常と出ない。"""
    today = _today()
    _seed_quotation(db, "東証", today - timedelta(days=1), "success",
                    1234, _now())
    _seed_fetch_run(db, _at(today, 1, 5), ok=7, ng=0)
    monkeypatch.delenv("ANALYSIS_DATABASE_URL", raising=False)

    soup, _ = _soup(client)
    tokyo = _item_cells(soup, "東証")
    _assert_normal(tokyo, "東証")
    _assert_count_in(tokyo["件数・内容"], 1234, "東証の件数・内容")
    for label in ("EDINET書類一覧", "J-Quants財務サマリー",
                  "J-Quants銘柄マスタ", "J-Quants日足",
                  "EDINET財務系列の抽出"):
        _assert_not_normal(_item_cells(soup, label), label)


# ------------------------------------------------------------ 3. 毎日の取得・反映

def test_daily_items_success(client, db, analysis):
    """毎日の取得・反映の各項目が記録どおりに正常表示される。"""
    today = _today()
    boundary = today - timedelta(days=DELAY_DAYS)
    _seed_edinet_index(analysis, today, _at(today, 1, 10), documents=3)
    _seed_jquants_fins(analysis, boundary, _at(today, 1, 10), rows=2)
    _seed_jquants_master(analysis, boundary, _at(today, 1, 10), rows=4)
    _seed_daily_bars(analysis, boundary, _at(today, 1, 10), rows=5)
    # 01:00固定の回として終わった成功（鮮度判定でも正常になる時刻）
    _seed_fetch_run(db, _at(today, 1, 5), ok=7, ng=0)
    holiday = today + timedelta(days=30)
    _seed_holidays(db, today, False,
                   [(holiday, "テスト祝日"),
                    (holiday + timedelta(days=1), "テスト祝日2")])

    soup, page = _soup(client)

    edinet = _item_cells(soup, "EDINET書類一覧")
    _assert_normal(edinet, "EDINET書類一覧")
    _assert_date_in(edinet["最新データ"], today, "EDINET書類一覧の最新データ")
    _assert_date_in(edinet["最終成功"], today, "EDINET書類一覧の最終成功")
    _assert_count_in(edinet["件数・内容"], 3, "EDINET書類一覧の件数・内容")
    assert "01:00" in edinet["次回予定"] or "1:00" in edinet["次回予定"]

    fins = _item_cells(soup, "J-Quants財務サマリー")
    _assert_normal(fins, "J-Quants財務サマリー")
    _assert_date_in(fins["最新データ"], boundary,
                    "J-Quants財務サマリーの最新データ")
    _assert_date_in(fins["最終成功"], today,
                    "J-Quants財務サマリーの最終成功")
    _assert_count_in(fins["件数・内容"], 2, "J-Quants財務サマリーの件数・内容")
    assert "01:00" in fins["次回予定"] or "1:00" in fins["次回予定"]
    # 遅延・出典依存の説明は画面に出さない（#949）
    assert "12週間" not in page

    master = _item_cells(soup, "J-Quants銘柄マスタ")
    _assert_normal(master, "J-Quants銘柄マスタ")
    _assert_date_in(master["最新データ"], boundary,
                    "J-Quants銘柄マスタの最新データ")
    _assert_date_in(master["最終成功"], today, "J-Quants銘柄マスタの最終成功")
    _assert_count_in(master["件数・内容"], 4, "J-Quants銘柄マスタの件数・内容")

    bars = _item_cells(soup, "J-Quants日足")
    _assert_normal(bars, "J-Quants日足")
    _assert_date_in(bars["最新データ"], boundary, "J-Quants日足の最新データ")
    _assert_date_in(bars["最終成功"], today, "J-Quants日足の最終成功")
    _assert_count_in(bars["件数・内容"], 5, "J-Quants日足の件数・内容")

    applied = _item_cells(soup, "蓄積データの反映")
    _assert_normal(applied, "蓄積データの反映")
    _assert_date_in(applied["最終成功"], today, "蓄積データの反映の最終成功")
    _assert_count_in(applied["件数・内容"], 7, "蓄積データの反映の件数・内容")
    assert "01:00" in applied["次回予定"], (
        f"反映の次回予定が01:00固定になっていません: {applied}")

    # 国債金利情報はキャッシュが無ければ記録なしで、正常と出さない
    jgb = _item_cells(soup, "国債金利情報")
    _assert_not_normal(jgb, "国債金利情報")
    assert "記録なし" in jgb["状態"], f"国債金利情報が記録なしではありません: {jgb}"

    holidays = _item_cells(soup, "祝日カレンダー")
    _assert_normal(holidays, "祝日カレンダー")
    _assert_date_in(holidays["最終成功"], today, "祝日カレンダーの最終成功")
    assert ("2" in holidays["件数・内容"]
            or any(v in holidays["最新データ"]
                   for v in _date_variants(holiday))), (
        f"祝日カレンダーの件数・最新データが分かりません: {holidays}")
    assert "年" in holidays["次回予定"], (
        f"祝日カレンダーの次回予定が年次と分かりません: {holidays}")


def test_stale_daily_progress_is_failure(client, db, analysis):
    """進捗が何日も進んでいない項目は失敗（赤字・未取得）になる。

    EDINET・J-Quants各項目には失敗そのものの記録が無いため、
    進捗の停滞を失敗として見せることがこの画面の役割になる。
    """
    today = _today()
    stale = today - timedelta(days=10)
    boundary_stale = today - timedelta(days=DELAY_DAYS + 10)
    _seed_edinet_index(analysis, stale, _at(stale, 1, 10), documents=1)
    _seed_jquants_fins(analysis, boundary_stale, _at(stale, 1, 10), rows=1)
    _seed_jquants_master(analysis, boundary_stale, _at(stale, 1, 10), rows=1)
    _seed_daily_bars(analysis, boundary_stale, _at(stale, 1, 10), rows=1)

    soup, _ = _soup(client)
    for label in ("EDINET書類一覧", "J-Quants財務サマリー",
                  "J-Quants銘柄マスタ", "J-Quants日足"):
        cells = _assert_failed_red(soup, label)
        assert "未取得" in str(cells) or "再試行" in str(cells), (
            f"{label} の未取得内容が分かりません: {cells}")


def test_backfill_in_progress_is_not_failure(client, db, analysis):
    """初回埋めの途中で最新分まで取得済みなら、失敗ではなく
    取得中（初回埋め中）と分かる表示になる。"""
    today = _today()
    boundary = today - timedelta(days=DELAY_DAYS)
    backfill_next = boundary - timedelta(days=100)
    backfill_from = boundary - timedelta(days=730)
    _seed_jquants_fins(analysis, boundary, _at(today, 1, 10), rows=1,
                       backfill_next=backfill_next,
                       backfill_from=backfill_from)
    _seed_daily_bars(analysis, boundary, _at(today, 1, 10), rows=1,
                     backfill_next=backfill_next,
                     backfill_from=backfill_from)

    soup, _ = _soup(client)
    for label in ("J-Quants財務サマリー", "J-Quants日足"):
        cells = _item_cells(soup, label)
        assert "失敗" not in cells["状態"], (
            f"{label} の初回埋め中が失敗表示です: {cells}")
        assert any(w in str(cells)
                   for w in ("初回埋め", "取得中", "進行中", "残り")), (
            f"{label} が初回埋め中と分かる表示ではありません: {cells}")


def test_apply_failure_keeps_last_success(client, db, analysis):
    """反映の直近バッチに失敗があれば赤字の失敗になり、
    最終成功は前回の全件成功、失敗件数が分かる。"""
    today = _today()
    yesterday = today - timedelta(days=1)
    _seed_fetch_run(db, _at(yesterday, 1, 5), ok=7, ng=0)
    _seed_fetch_run(db, _at(today, 1, 5), ok=4, ng=3)

    soup, _ = _soup(client)
    cells = _assert_failed_red(soup, "蓄積データの反映")
    _assert_date_in(cells["最終成功"], yesterday, "蓄積データの反映の最終成功")
    _assert_count_in(cells["件数・内容"], 3, "蓄積データの反映の失敗件数")


def test_holiday_refresh_failed(client, db, analysis):
    """祝日カレンダーの更新失敗は赤字の失敗になり、
    最終成功日が残る。"""
    today = _today()
    last_success = today - timedelta(days=400)
    _seed_holidays(db, last_success, True,
                   [(today + timedelta(days=30), "テスト祝日")])

    soup, _ = _soup(client)
    cells = _assert_failed_red(soup, "祝日カレンダー")
    _assert_date_in(cells["最終成功"], last_success,
                    "祝日カレンダーの最終成功")


# ------------------------------------------------------------ 4. 株式相場表

def test_quotation_success_failure_and_no_record(client, db, analysis):
    """相場表は市場ごとに成功・失敗（赤字・未取得・最終成功保持）・
    記録なしが区別される。"""
    today = _today()
    snap = today - timedelta(days=1)
    prev_snap = today - timedelta(days=4)
    _seed_quotation(db, "東証", snap, "success", 1234, _now())
    _seed_quotation(db, "名証", prev_snap, "success", 100,
                    _at(prev_snap, 9, 30))
    _seed_quotation(db, "名証", snap, "failed", 0, _at(today, 9, 30),
                    error="日報PDFを取得できませんでした")
    _seed_quotation(db, "福証", snap, "success", 200, _now())
    # 札証は記録なし

    soup, _ = _soup(client)

    tokyo = _item_cells(soup, "東証")
    _assert_normal(tokyo, "東証")
    _assert_date_in(tokyo["最新データ"], snap, "東証の最新データ")
    _assert_count_in(tokyo["件数・内容"], 1234, "東証の件数・内容")
    assert "手動" in tokyo["次回予定"], (
        f"東証の次回予定が手動ダウンロードと分かりません: {tokyo}")

    nagoya = _assert_failed_red(soup, "名証日報")
    assert "未取得" in str(nagoya) or "再試行" in str(nagoya), (
        f"名証日報の未取得内容が分かりません: {nagoya}")
    _assert_date_in(nagoya["最終成功"], prev_snap, "名証日報の最終成功")
    assert any(w in nagoya["次回予定"]
               for w in ("9:00", "09:00", "次の取引日")), (
        f"名証日報の次回予定（次の取引日9時以降）が分かりません: {nagoya}")

    _assert_normal(_item_cells(soup, "福証日報"), "福証日報")
    _assert_not_normal(_item_cells(soup, "札証日報"), "札証日報")


# ------------------------------------------------------------ 5. 常時処理

def test_extraction_success(client, db, analysis):
    """抽出が完了だけなら正常で、最終成功と件数が分かる。"""
    today = _today()
    _seed_extraction_job(analysis, "9999", "done", _at(today, 10, 0))
    _seed_extraction_job(analysis, "9998", "done", _at(today, 11, 0))
    for code in ("9999", "9998"):
        analysis.execute(
            "INSERT INTO edinet_financial_extractions"
            "(stock_code, status, source_doc_ids, extracted_at)"
            " VALUES (%s, 'ok', %s, %s)",
            (code, Jsonb(["S100TEST0"]), _at(today, 11, 0)))
    analysis.commit()

    soup, _ = _soup(client)
    cells = _item_cells(soup, "EDINET財務系列の抽出")
    _assert_normal(cells, "EDINET財務系列の抽出")
    _assert_date_in(cells["最終成功"], today, "抽出の最終成功")
    _assert_count_in(cells["件数・内容"], 2, "抽出の件数・内容")
    assert any(w in cells["次回予定"] for w in ("常時", "随時")), (
        f"抽出の次回予定が常時処理と分かりません: {cells}")


def test_extraction_failure_and_pending(client, db, analysis):
    """抽出に失敗があれば赤字の失敗になり、失敗・処理待ちの
    件数が分かる。"""
    today = _today()
    _seed_extraction_job(analysis, "9999", "done", _at(today, 10, 0))
    _seed_extraction_job(analysis, "9998", "failed", _at(today, 11, 0),
                         reason="書類を取得できませんでした")
    _seed_extraction_job(analysis, "9997", "pending", _at(today, 12, 0))

    soup, _ = _soup(client)
    cells = _assert_failed_red(soup, "EDINET財務系列の抽出")
    _assert_count_in(cells["件数・内容"], 1, "抽出の失敗件数")
    assert any(w in str(cells) for w in ("処理待ち", "未処理", "待ち")), (
        f"抽出の処理待ちが分かりません: {cells}")


def test_extraction_pending_only_is_not_normal(client, db, analysis):
    """処理待ちだけの抽出を正常・成功と出さない。"""
    today = _today()
    _seed_extraction_job(analysis, "9999", "pending", _at(today, 10, 0))

    soup, _ = _soup(client)
    cells = _item_cells(soup, "EDINET財務系列の抽出")
    _assert_not_normal(cells, "EDINET財務系列の抽出")
    assert any(w in str(cells)
               for w in ("処理待ち", "未処理", "実行中", "待ち")), (
        f"抽出が処理待ちと分かる表示ではありません: {cells}")


# ------------------------------------------------------------ 6. 文言・画面仕様

def test_help_wording_matches_reality(client, db, analysis):
    """ヘルプ文言は実態（銘柄名EDINET・予想J-Quants・
    指標EDINET計算）に合い、Yahoo時代の取得文言が残らない。"""
    _, page = _soup(client)
    assert "Yahoo" not in page
    # 銘柄名まで J-Quants 反映とする旧い説明が残っていない
    assert "銘柄名・市場・業種のJ-Quants" not in page
    assert "配当予想・銘柄名" not in page
    # 実態の出典が画面から分かる
    assert "EDINET" in page
    assert "J-Quants" in page
    assert "予想" in page


def test_screen_spec_follows_new_screen():
    """画面仕様 docs/screens/data-update.md が新画面に追随する。"""
    text = (REPO_ROOT / "docs" / "screens" / "data-update.md").read_text(
        encoding="utf-8")
    assert "データ取得結果" in text
    for label in ALL_ITEMS:
        assert label in text, f"画面仕様に項目「{label}」がありません"
    for group in GROUPS:
        assert group in text, f"画面仕様に区分「{group}」がありません"
    for old in ("取得履歴（直近3回）", "日次データ（直近3回）",
                "最新の取得値", "今すぐ更新", "設定の開始時刻"):
        assert old not in text, f"画面仕様に旧表示「{old}」が残っています"
    assert "01:00" in text, "画面仕様に01:00固定が書かれていません"
    assert "次の営業日9:30頃" in text, (
        "画面仕様に国債金利情報の次回予定が書かれていません")


# ------------------------------------------------------------ 7. 鮮度判定
# レビュー要対応1: 直近記録が成功でも、次回予定を過ぎて新しい成功が
# 無ければ失敗（赤字）として未取得内容と最終成功を出す。
# 東証（手動ダウンロード）は手動前提のため対象外。
# 現在時刻は _freeze_data_page_time で固定する（Issue #814）。

def test_stale_apply_success_is_failure(client, db, analysis, monkeypatch):
    """反映の成功が30日前で止まっていれば、失敗記録が無くても
    失敗（赤字・未取得）になり最終成功が残る。

    現在時刻は猶予（01:00＋6時間）を過ぎた20:00に固定する。
    固定しないと01:00〜07:00の猶予中は正常表示になり落ちる。
    """
    today = _today()
    _freeze_data_page_time(monkeypatch, _at(today, 20, 0))
    stale_day = today - timedelta(days=30)
    _seed_fetch_run(db, _at(stale_day, 1, 5), ok=7, ng=0)

    soup, _ = _soup(client)
    cells = _assert_failed_red(soup, "蓄積データの反映")
    assert "未取得" in str(cells) or "再試行" in str(cells), (
        f"蓄積データの反映の未取得内容が分かりません: {cells}")
    _assert_date_in(cells["最終成功"], stale_day, "蓄積データの反映の最終成功")


def test_stale_apply_within_grace_is_not_failure(
        client, db, analysis, monkeypatch):
    """猶予（01:00＋6時間）の中では、成功が古くてもまだ失敗に
    しない（実行中の可能性があるため）。"""
    today = _today()
    _freeze_data_page_time(monkeypatch, _at(today, 3, 0))
    stale_day = today - timedelta(days=30)
    _seed_fetch_run(db, _at(stale_day, 1, 5), ok=7, ng=0)

    soup, _ = _soup(client)
    _assert_normal(_item_cells(soup, "蓄積データの反映"), "蓄積データの反映")


def test_recent_apply_success_is_normal(client, db, analysis, monkeypatch):
    """直近の開始予定の回が成功していれば正常のまま。"""
    today = _today()
    moment = _at(today, 20, 0)
    _freeze_data_page_time(monkeypatch, moment)
    _seed_fetch_run(db, moment - timedelta(hours=2), ok=7, ng=0)

    soup, _ = _soup(client)
    _assert_normal(_item_cells(soup, "蓄積データの反映"), "蓄積データの反映")


def test_stale_quotation_success_is_failure_and_tse_exempt(
        client, db, analysis, monkeypatch):
    """名証・福証・札証日報の成功が30日前で止まっていれば失敗
    （赤字・未取得）になり、東証（手動）は対象外で正常のまま。"""
    today = _today()
    _freeze_data_page_time(monkeypatch, _at(today, 20, 0))
    stale_day = today - timedelta(days=30)
    for market in ("東証", "名証", "福証", "札証"):
        _seed_quotation(db, market, stale_day, "success", 100,
                        _at(stale_day, 9, 30))

    soup, _ = _soup(client)
    for label in ("名証日報", "福証日報", "札証日報"):
        cells = _assert_failed_red(soup, label)
        assert "未取得" in str(cells) or "再試行" in str(cells), (
            f"{label} の未取得内容が分かりません: {cells}")
        _assert_date_in(cells["最終成功"], stale_day, f"{label}の最終成功")
    _assert_normal(_item_cells(soup, "東証"), "東証")


def test_stale_holiday_success_is_failure(client, db, analysis, monkeypatch):
    """祝日カレンダーの最終成功が365日を超えて古ければ、
    更新失敗の記録が無くても失敗（赤字・未取得）になる。"""
    today = _today()
    _freeze_data_page_time(monkeypatch, _at(today, 20, 0))
    last_success = today - timedelta(days=400)
    _seed_holidays(db, last_success, False,
                   [(today + timedelta(days=30), "テスト祝日")])

    soup, _ = _soup(client)
    cells = _assert_failed_red(soup, "祝日カレンダー")
    assert "未取得" in str(cells) or "再試行" in str(cells), (
        f"祝日カレンダーの未取得内容が分かりません: {cells}")
    _assert_date_in(cells["最終成功"], last_success, "祝日カレンダーの最終成功")


def test_holiday_at_365_days_is_not_failure(
        client, db, analysis, monkeypatch):
    """最終成功からちょうど365日は更新予定日であり、猶予として
    まだ失敗にしない（365日を超えたら失敗）。"""
    today = _today()
    _freeze_data_page_time(monkeypatch, _at(today, 20, 0))
    _seed_holidays(db, today - timedelta(days=365), False,
                   [(today + timedelta(days=30), "テスト祝日")])

    soup, _ = _soup(client)
    _assert_normal(_item_cells(soup, "祝日カレンダー"), "祝日カレンダー")


def test_screen_spec_describes_freshness():
    """画面仕様に鮮度判定（猶予の置き方）が書かれている。"""
    text = (REPO_ROOT / "docs" / "screens" / "data-update.md").read_text(
        encoding="utf-8")
    for word in ("鮮度", "猶予", "前取引日分", "365日"):
        assert word in text, f"画面仕様に鮮度判定の「{word}」がありません"


# ------------------------------------------------------------ 8. 国債キャッシュ
# #638のファイル保存キャッシュ（JGB_YIELD_CACHE_PATH）を参照する。
# conftest がテストごとに隔離したパスへ実形式のJSONを置く。

def _write_jgb_cache(reference_date, fetched_at, yield_percent=2.681):
    path = os.environ["JGB_YIELD_CACHE_PATH"]
    with open(path, "w", encoding="utf-8") as f:
        json.dump({
            "reference_date": reference_date.isoformat(),
            "yield_percent": yield_percent,
            "source_url": "https://www.mof.go.jp/jgbs/reference/"
                          "interest_rate/jgbcm.csv",
            "fallback": False,
            "fetched_at": fetched_at.isoformat(),
        }, f)


def test_jgb_cache_shown_as_normal(client, db, analysis):
    """キャッシュがあれば基準日・取得日時・10年利回りを正常表示し、
    次回予定は次の営業日9:30頃になる。"""
    today = _today()
    reference = today - timedelta(days=1)
    fetched = _at(today, 9, 35)
    _write_jgb_cache(reference, fetched)

    soup, _ = _soup(client)
    jgb = _item_cells(soup, "国債金利情報")
    _assert_normal(jgb, "国債金利情報")
    _assert_date_in(jgb["最新データ"], reference, "国債金利情報の最新データ")
    _assert_date_in(jgb["最終成功"], today, "国債金利情報の最終成功")
    assert "09:35" in jgb["最終成功"] or "9:35" in jgb["最終成功"], jgb
    assert "2.681" in jgb["件数・内容"], jgb
    assert "10年" in jgb["件数・内容"], jgb
    assert "%" in jgb["件数・内容"], jgb
    assert "次の営業日" in jgb["次回予定"], jgb
    assert "9:30" in jgb["次回予定"], jgb


def test_jgb_broken_cache_is_no_record(client, db, analysis):
    """壊れたキャッシュは無いものとして記録なしにし、正常と出さない。"""
    path = os.environ["JGB_YIELD_CACHE_PATH"]
    with open(path, "w", encoding="utf-8") as f:
        f.write("not json")

    soup, _ = _soup(client)
    jgb = _item_cells(soup, "国債金利情報")
    _assert_not_normal(jgb, "国債金利情報")
    assert "記録なし" in jgb["状態"], jgb
