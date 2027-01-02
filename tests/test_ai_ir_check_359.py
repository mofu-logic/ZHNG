"""Issue #359: 保有株のニュース（手動実行・2段構え）のテスト。

仕様（Issue #359 最新コメント 2026-12-16 と本実装指示）:
- サマリー画面に「保有株のニュース」節と取得ボタン。手動実行のみ。
- 対象は所有銘柄のみ。公式IR限定・直近1日・2段構え
  （1段目: 一覧確認でインパクト/サマリ/PDFリンク、インパクト中以上だけ
  2段目で開示PDFをプログラム側取得し数値・理由を足す）。
- reasoning_effort は medium 固定（接続設定には追加しない設計判断）。
- 特筆なしは表示対象外。出力はインパクト/サマリ/内容＋PDF直接リンク。
- 文脈に今日の日付・対象期間を入れる。「特筆なし」は機械判定できる。
- 実行中はスピナー＋経過時間＋進捗（何件中何件）。1銘柄失敗で全体を
  止めない。結果はDB保存し、サマリー再表示で前回結果と実行日時が見える。

実時刻・実ネットワークには依存しない（モデル呼び出し・ページ取得は
フェイクに差し替える。日付は引数で固定する）。
"""
import json
from datetime import date

import httpx
import pytest

from app.core import ai_chat_client
from app.core import ai_ir_check as ir
from conftest import seed_settings, seed_stock_holding

TODAY = date(2026, 12, 16)
CONNECTION = {
    "id": 1, "name": "接続A", "endpoint": "http://model.invalid/v1",
    "api_key": None, "model": "model-a", "tools_enabled": True,
    "timeout_seconds": 600, "max_tool_rounds": None,
    "temperature": None, "top_p": None, "top_k": None,
    "repeat_penalty": None,
}


def _seed_connection(db, name="接続A", tools_enabled=True):
    row = db.execute(
        "INSERT INTO ai_connections(name, endpoint, api_key, model,"
        " tools_enabled) VALUES (%s, 'http://model.invalid/v1', NULL,"
        " 'model-a', %s) RETURNING id",
        (name, tools_enabled),
    ).fetchone()
    db.commit()
    return row["id"]


# ---------------------------------------------------------------- parse

def test_parse_stage1_no_impact_variants():
    assert ir.parse_stage1("特筆なし") is None
    # 後ろに説明が付いても機械判定できる
    assert ir.parse_stage1("特筆なし（直近1日の発表はありません）") is None
    assert ir.parse_stage1("  特筆なし\n補足の説明") is None


def test_parse_stage1_impact_summary_pdf_and_list():
    parsed = ir.parse_stage1(
        "インパクト：高\n"
        "サマリ：業績予想の上方修正と増配を発表\n"
        "一覧URL：https://example.co.jp/ir/news/\n"
        "PDF：https://example.co.jp/ir/news/20261216.pdf\n"
    )
    assert parsed["impact"] == "高"
    assert parsed["summary"] == "業績予想の上方修正と増配を発表"
    assert parsed["pdf_url"] == "https://example.co.jp/ir/news/20261216.pdf"
    assert parsed["list_url"] == "https://example.co.jp/ir/news/"


def test_parse_stage1_pdf_none_and_missing_list():
    parsed = ir.parse_stage1("インパクト: 低\nサマリ: 役員人事\nPDF：なし")
    assert parsed["impact"] == "低"
    assert parsed["pdf_url"] is None
    assert parsed["list_url"] is None


def test_parse_stage1_unparseable_raises():
    with pytest.raises(ValueError):
        ir.parse_stage1("よく分かりませんでした")
    with pytest.raises(ValueError):
        ir.parse_stage1("")


def test_extract_pdf_links_from_link_appendix():
    text = (
        "一覧本文\n\n## ページ内のリンク（描画取得時に収集）\n"
        "- 業績予想の修正: https://example.co.jp/ir/a.pdf\n"
        "- 会社概要: https://example.co.jp/about/\n"
        "- 決算短信: https://example.co.jp/ir/b.PDF?x=1\n"
    )
    assert ir.extract_pdf_links(text) == [
        "https://example.co.jp/ir/a.pdf",
        "https://example.co.jp/ir/b.PDF?x=1",
    ]
    assert ir.extract_pdf_links("リンクなし") == []


# ---------------------------------------------------------------- 1銘柄

def _stage1(answer, captured=None):
    def run(connection, messages):
        if captured is not None:
            captured["connection"] = connection
            captured["messages"] = messages
        return answer
    return run


def test_check_one_no_impact_returns_none_and_context_has_dates():
    captured = {}
    item = ir.check_one_stock(
        CONNECTION, "9999", "テスト銘柄", TODAY,
        run_stage1=_stage1("特筆なし", captured))
    assert item is None
    joined = "\n".join(m["content"] for m in captured["messages"])
    assert "2026-12-16" in joined  # 今日の日付
    assert "2026-12-15" in joined  # 対象期間の開始（前日）
    assert "公式IR" in joined
    assert "集約" in joined  # 集約サイト禁止の指示


def test_check_one_low_impact_skips_stage2():
    def fetch(url):
        raise AssertionError("インパクト低で2段目を取得してはいけない")
    item = ir.check_one_stock(
        CONNECTION, "9999", "テスト銘柄", TODAY,
        run_stage1=_stage1(
            "インパクト：低\nサマリ：役員人事のお知らせ\n"
            "PDF：https://example.co.jp/a.pdf"),
        fetch_text=fetch)
    assert item["impact"] == "低"
    assert item["summary"] == "役員人事のお知らせ"
    assert item["content"] is None
    assert item["pdf_url"] == "https://example.co.jp/a.pdf"


def test_check_one_high_reads_pdf_and_adds_content():
    captured = {}

    def post_chat(connection, messages, **kwargs):
        captured["kwargs"] = kwargs
        captured["messages"] = messages
        return {"choices": [{"message": {
            "content": "営業利益を100億円から120億円へ上方修正した。"}}]}

    item = ir.check_one_stock(
        CONNECTION, "9999", "テスト銘柄", TODAY,
        run_stage1=_stage1(
            "インパクト：高\nサマリ：業績予想の上方修正\n"
            "一覧URL：https://example.co.jp/ir/\nPDF：なし"),
        fetch_text=lambda url: (
            "一覧\n- 業績予想の修正: https://example.co.jp/ir/a.pdf"
            if url.endswith("/ir/")
            else "開示本文。" * 50),
        post_chat=post_chat)
    assert item["pdf_url"] == "https://example.co.jp/ir/a.pdf"
    assert "120億円" in item["content"]
    # reasoning_effort は medium 固定で渡る
    assert captured["kwargs"]["extra_params"] == {
        "reasoning_effort": "medium"}


def test_check_one_pdf_unreadable_marks_unconfirmed():
    def fetch(url):
        raise RuntimeError("取得できませんでした")
    item = ir.check_one_stock(
        CONNECTION, "9999", "テスト銘柄", TODAY,
        run_stage1=_stage1(
            "インパクト：中\nサマリ：自己株式の取得\n"
            "PDF：https://example.co.jp/a.pdf"),
        fetch_text=fetch)
    assert item["content"].startswith("数値未確認")
    assert item["pdf_url"] == "https://example.co.jp/a.pdf"


def test_check_one_no_pdf_link_marks_unconfirmed():
    item = ir.check_one_stock(
        CONNECTION, "9999", "テスト銘柄", TODAY,
        run_stage1=_stage1(
            "インパクト：中\nサマリ：自己株式の取得\nPDF：なし"),
        fetch_text=lambda url: "リンクのない一覧")
    assert item["content"].startswith("数値未確認")
    assert item["pdf_url"] is None


def test_check_one_stage2_generation_failure_marks_unconfirmed():
    def post_chat(connection, messages, **kwargs):
        raise RuntimeError("APIに接続できませんでした")
    item = ir.check_one_stock(
        CONNECTION, "9999", "テスト銘柄", TODAY,
        run_stage1=_stage1(
            "インパクト：高\nサマリ：上方修正\n"
            "PDF：https://example.co.jp/a.pdf"),
        fetch_text=lambda url: "開示本文。" * 50,
        post_chat=post_chat)
    assert item["content"].startswith("数値未確認")


# ---------------------------------------------------------------- 実行全体

def test_run_ir_check_saves_items_progress_and_isolates_failure(db):
    seed_settings(db)
    seed_stock_holding(db, code="1111", name="銘柄A")
    seed_stock_holding(db, code="2222", name="銘柄B")
    seed_stock_holding(db, code="3333", name="銘柄C", shares=0)
    conn_id = _seed_connection(db)
    with ir.db() as conn:
        run = ir.start_ir_check(conn)
    assert run["connection_id"] == conn_id

    def check_one(connection, code, name, today):
        if code == "1111":
            return {"impact": "高", "summary": "上方修正",
                    "content": "営業利益を上方修正した。",
                    "pdf_url": "https://example.co.jp/a.pdf"}
        raise RuntimeError("APIに接続できませんでした: ConnectError")

    ir.run_ir_check(run["id"], today=TODAY, check_one=check_one)

    with ir.db() as conn:
        latest = ir.latest_ir_check(conn)
    # 所有銘柄のみ（shares=0 の 3333 は対象外）
    assert latest["total_count"] == 2
    assert latest["done_count"] == 2
    assert latest["status"] == "succeeded"
    assert latest["started_at_text"]
    assert len(latest["items"]) == 1
    assert latest["items"][0]["code"] == "1111"
    assert latest["items"][0]["impact"] == "高"
    assert len(latest["failures"]) == 1
    assert latest["failures"][0]["code"] == "2222"
    assert "接続できません" in latest["failures"][0]["error"]


def test_run_ir_check_all_failed_marks_run_failed_with_remedy(db):
    seed_settings(db)
    seed_stock_holding(db, code="1111", name="銘柄A")
    _seed_connection(db)
    with ir.db() as conn:
        run = ir.start_ir_check(conn)

    def check_one(connection, code, name, today):
        raise RuntimeError("APIに接続できませんでした: ConnectError")

    ir.run_ir_check(run["id"], today=TODAY, check_one=check_one)
    with ir.db() as conn:
        latest = ir.latest_ir_check(conn)
    assert latest["status"] == "failed"
    assert "接続できません" in latest["error"]
    assert "モデル" in latest["error"]  # 対処が分かる文言


def test_start_ir_check_requires_tools_enabled_connection(db):
    seed_settings(db)
    _seed_connection(db, tools_enabled=False)
    with ir.db() as conn:
        with pytest.raises(ir.IrCheckError) as excinfo:
            ir.start_ir_check(conn)
    assert "設定" in str(excinfo.value)


def test_start_ir_check_rejects_concurrent_run(db):
    seed_settings(db)
    _seed_connection(db)
    with ir.db() as conn:
        ir.start_ir_check(conn)
        with pytest.raises(ir.IrCheckError):
            ir.start_ir_check(conn)


def test_latest_ir_check_none_when_never_run(db):
    seed_settings(db)
    with ir.db() as conn:
        assert ir.latest_ir_check(conn) is None


# ---------------------------------------------------------------- API・画面

def test_api_start_and_latest(client, db, monkeypatch):
    seed_settings(db)
    seed_stock_holding(db, code="1111", name="銘柄A")
    _seed_connection(db)
    from app.routes import ai_ir_checks
    monkeypatch.setattr(
        ai_ir_checks, "run_ir_check",
        lambda run_id: ir.run_ir_check(
            run_id, today=TODAY,
            check_one=lambda c, code, name, today: {
                "impact": "中", "summary": "増配",
                "content": "1株配当を増額した。", "pdf_url": None}))
    res = client.post("/api/v1/ir-checks")
    assert res.status_code == 201, res.text
    latest = client.get("/api/v1/ir-checks/latest")
    assert latest.status_code == 200
    body = latest.json()
    assert body["status"] == "succeeded"
    assert body["done_count"] == 1
    assert body["items"][0]["summary"] == "増配"


def test_api_start_without_connection_shows_detail(client, db):
    seed_settings(db)
    res = client.post("/api/v1/ir-checks")
    assert res.status_code == 409
    assert "設定" in res.json()["detail"]


def test_summary_page_shows_ir_section_and_saved_result(client, db):
    seed_settings(db)
    seed_stock_holding(db, code="1111", name="銘柄A")
    _seed_connection(db)
    with ir.db() as conn:
        run = ir.start_ir_check(conn)
    ir.run_ir_check(
        run["id"], today=TODAY,
        check_one=lambda c, code, name, today: {
            "impact": "高", "summary": "業績予想の上方修正",
            "content": "営業利益を上方修正した。",
            "pdf_url": "https://example.co.jp/ir/a.pdf"})
    page = client.get("/summary").text
    assert "保有株のニュース" in page
    # 取得操作はデータ更新画面にある（#1035）
    assert "保有株のニュースを取得する" not in page
    assert "保有株のニュースを取得する" in client.get("/data").text
    assert "業績予想の上方修正" in page
    assert "営業利益を上方修正した。" in page
    assert "https://example.co.jp/ir/a.pdf" in page
    # 実行日時が表示される
    assert "実行" in page


def test_summary_page_ir_section_empty_state_and_running(client, db):
    seed_settings(db)
    page = client.get("/summary").text
    assert "保有株のニュース" in page
    assert "保有株のニュースを取得する" not in page
    assert "まだ" in page
    _seed_connection(db)
    with ir.db() as conn:
        ir.start_ir_check(conn)
    page = client.get("/summary").text
    assert "spinner" in page
    assert "経過" in page


# ---------------------------------------------------------------- post_chat

class _FakeResponse:
    status_code = 200
    headers = {"content-type": "application/json"}

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def read(self):
        return b""

    def close(self):
        pass

    def json(self):
        return {"choices": [{"message": {"content": "回答"}}]}


def test_post_chat_extra_params_merged_into_payload(monkeypatch):
    captured = {}

    class FakeClient:
        def __init__(self, *a, **k):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

        def stream(self, method, url, json=None, headers=None, **k):
            captured["payload"] = json
            return _FakeResponse()

        def close(self):
            pass

    monkeypatch.setattr(httpx, "Client", FakeClient)
    body = ai_chat_client.post_chat(
        dict(CONNECTION), [{"role": "user", "content": "x"}],
        extra_params={"reasoning_effort": "medium"})
    assert captured["payload"]["reasoning_effort"] == "medium"
    assert json.dumps(body)


# ---------------------------------------------------------------- 追加分岐

def test_run_stage1_uses_tool_loop_with_medium(monkeypatch):
    captured = {}

    def fake_post_chat(connection, messages, tools=None, timeout=None,
                       is_cancelled=None, extra_params=None):
        captured["tools"] = [t["function"]["name"] for t in tools]
        captured["extra_params"] = extra_params
        return {"choices": [{"message": {"content": "特筆なし"}}]}

    monkeypatch.setattr(ir, "_post_chat", fake_post_chat)
    answer = ir._run_stage1(
        dict(CONNECTION), ir._stage1_messages("9999", "テスト銘柄", TODAY))
    assert answer == "特筆なし"
    assert captured["tools"] == ["web_search", "web_fetch"]
    assert captured["extra_params"] == {"reasoning_effort": "medium"}


def test_check_one_list_fetch_failure_marks_unconfirmed():
    def fetch(url):
        raise RuntimeError("一覧を取得できません")
    item = ir.check_one_stock(
        CONNECTION, "9999", "テスト銘柄", TODAY,
        run_stage1=_stage1(
            "インパクト：中\nサマリ：増配\n"
            "一覧URL：https://example.co.jp/ir/\nPDF：なし"),
        fetch_text=fetch)
    assert item["content"].startswith("数値未確認")
    assert item["pdf_url"] is None


def test_check_one_short_pdf_text_marks_unconfirmed():
    item = ir.check_one_stock(
        CONNECTION, "9999", "テスト銘柄", TODAY,
        run_stage1=_stage1(
            "インパクト：高\nサマリ：上方修正\n"
            "PDF：https://example.co.jp/a.pdf"),
        fetch_text=lambda url: "短い")
    assert item["content"].startswith("数値未確認")


def test_run_ir_check_missing_run_is_noop(db):
    seed_settings(db)
    ir.run_ir_check(999999, today=TODAY)  # 例外にならない


def test_run_ir_check_connection_deleted_fails_with_remedy(db):
    seed_settings(db)
    seed_stock_holding(db, code="1111", name="銘柄A")
    conn_id = _seed_connection(db)
    with ir.db() as conn:
        run = ir.start_ir_check(conn)
        conn.execute(
            "DELETE FROM ai_connections WHERE id = %s", (conn_id,))
        conn.commit()
    ir.run_ir_check(run["id"], today=TODAY)
    with ir.db() as conn:
        latest = ir.latest_ir_check(conn)
    assert latest["status"] == "failed"
    assert "設定画面" in latest["error"]


def test_api_latest_never_run(client, db):
    seed_settings(db)
    body = client.get("/api/v1/ir-checks/latest").json()
    assert body["status"] == "never_run"
    assert body["items"] == []


def test_startup_sweep_ir_check_error_uses_section_name(db):
    from app.db import initialize_database
    db.execute(
        "INSERT INTO ai_ir_check_runs(status, started_at, total_count)"
        " VALUES (%s, now(), 1)", ("running",))
    db.commit()
    initialize_database(db)
    row = db.execute(
        "SELECT status, error FROM ai_ir_check_runs"
        " ORDER BY id DESC LIMIT 1").fetchone()
    assert row["status"] == "failed"
    assert row["error"].startswith("保有株のニュースを取得できませんでした")
