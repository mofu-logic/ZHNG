"""Issue #75 第2段の補完テスト。

test_ai_consultation_exec.py が固定する契約のうち、Markdown 描画の
各要素、文脈組み立ての材料が欠けたケース、外部 API 呼び出しの
失敗分岐、履歴フラグメントの端ケースを補う。
"""
import httpx
import pytest

from app.core import ai_consultation as ac
from app.core import ai_context as actx
from app.core import ai_markdown as md
from app.routes.ai_consultations import ConsultationIn, _request_text

CODE = "9999"


# ------------------------------------------------------------ Markdown

def test_render_markdown_lists_hr_and_links():
    text = (
        "# 見出し1\n\n段落の *強調* と `code` です。\n\n"
        "- 項目1\n- 項目2\n\n1. 手順1\n2. 手順2\n\n---\n\n"
        "[安全なリンク](https://example.com) と "
        "[危険なリンク](javascript:alert)\n"
    )
    out = md.render_markdown(text)
    assert "<h1>見出し1</h1>" in out
    assert "<em>強調</em>" in out and "<code>code</code>" in out
    assert "<ul><li>項目1</li><li>項目2</li></ul>" in out
    assert "<ol><li>手順1</li><li>手順2</li></ol>" in out
    assert "<hr" in out
    assert '<a href="https://example.com">安全なリンク</a>' in out
    assert "javascript:" not in out and "危険なリンク" in out


def test_render_markdown_drops_style_and_iframe_blocks():
    out = md.render_markdown(
        "本文です。\n\n<style>body{color:red}</style>\n\n"
        "<iframe src='https://evil.test'>埋め込み</iframe>\n\n続きです。")
    assert "color:red" not in out and "埋め込み" not in out
    assert "本文です" in out and "続きです" in out


def test_sanitize_unwraps_disallowed_tags_and_attributes():
    out = md._sanitize(
        '<div onclick="evil()">a</div><p title="t">b</p><span>c</span>')
    assert "onclick" not in out and "title" not in out
    assert "<div" not in out and "<span" not in out
    assert "a" in out and "b" in out and "c" in out


def test_render_markdown_empty_input():
    assert md.render_markdown("") == ""
    assert md.render_markdown(None) == ""


# ------------------------------------------------------------ 文脈組み立て

def test_context_with_stock_only(db):
    db.execute(
        "INSERT INTO stocks(code, name, market) VALUES (%s, '単体銘柄',"
        " '東証')", (CODE,))
    db.commit()
    ctx = actx.build_context(db, CODE)
    assert "単体銘柄" in ctx and "現在値は未取得" in ctx
    assert "保有なし" in ctx
    assert "配当・優待の情報は未登録" in ctx
    assert "既存の判断は未登録" in ctx
    assert "直近の売買履歴はありません" in ctx


def test_context_price_falls_back_to_snapshot(db):
    db.execute(
        "INSERT INTO stocks(code, name, market) VALUES (%s, '補完銘柄',"
        " '東証')", (CODE,))
    db.execute(
        "INSERT INTO daily_snapshots(code, snap_date, close_price,"
        " prev_close) VALUES (%s, '2026-11-25', 700, 650)", (CODE,))
    db.commit()
    ctx = actx.build_context(db, CODE)
    assert "現在値: 700円" in ctx and "前日終値: 650円" in ctx


def test_context_benefit_only_stock(db):
    db.execute(
        "INSERT INTO stocks(code, name, market) VALUES (%s, '優待銘柄',"
        " '東証')", (CODE,))
    db.execute(
        "INSERT INTO benefits(code, benefit_status, benefit_value,"
        " benefit_desc) VALUES (%s, 'あり', 3000, '食事券')", (CODE,))
    db.commit()
    ctx = actx.build_context(db, CODE)
    assert "優待体感額: 3,000円" in ctx and "食事券" in ctx


def test_context_holding_without_price(db):
    db.execute(
        "INSERT INTO stocks(code, name, market) VALUES (%s, '無価格銘柄',"
        " '東証')", (CODE,))
    db.execute(
        "INSERT INTO holdings(code, account_type, avg_price, shares,"
        " broker) VALUES (%s, 'NISA', 500, 200, 'テスト証券')",
        (CODE,))
    db.commit()
    ctx = actx.build_context(db, CODE)
    assert "NISA" in ctx and "テスト証券" in ctx and "200株" in ctx
    assert "評価額" not in ctx


# ------------------------------------------------------------ 外部 API 呼び出し

_CONN = {"endpoint": "https://ai.example.test/v1", "api_key": None,
         "model": "m1"}


class _Resp:
    def __init__(self, status_code=200, payload=None, bad_json=False):
        self.status_code = status_code
        self.headers = {"content-type": "application/json"}
        self._payload = payload
        self._bad_json = bad_json

    # ストリーミング化（#470）: JSON を返す接続先の形。
    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def read(self):
        return b""

    def close(self):
        pass

    def json(self):
        if self._bad_json:
            raise ValueError("not json")
        return self._payload


def _install_client(monkeypatch, resp=None, exc=None):
    class FakeClient:
        def __init__(self, *a, **k):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *exc_info):
            return False

        def post(self, url, json=None, headers=None, **k):
            if exc is not None:
                raise exc
            return resp

        def stream(self, method, url, json=None, headers=None, **k):
            # ストリーミング化（#470）: JSON 応答の接続先として返す
            return self.post(url, json=json, headers=headers)

        def close(self):
            pass

    monkeypatch.setattr(httpx, "Client", FakeClient)


def test_call_connect_error_becomes_runtime_error(monkeypatch):
    _install_client(monkeypatch, exc=httpx.ConnectError(
        "boom", request=httpx.Request("POST", "https://ai.example.test")))
    with pytest.raises(RuntimeError, match="接続できませんでした"):
        ac._call_chat_completions(_CONN, [])


def test_call_invalid_json_body(monkeypatch):
    _install_client(monkeypatch, resp=_Resp(200, bad_json=True))
    with pytest.raises(RuntimeError, match="不正"):
        ac._call_chat_completions(_CONN, [])


def test_call_error_status_without_summary(monkeypatch):
    _install_client(monkeypatch, resp=_Resp(503, {}))
    with pytest.raises(RuntimeError, match="503"):
        ac._call_chat_completions(_CONN, [])


def test_call_error_status_with_string_error(monkeypatch):
    _install_client(monkeypatch, resp=_Resp(400, {"error": "bad request x"}))
    with pytest.raises(RuntimeError, match="bad request x"):
        ac._call_chat_completions(_CONN, [])


def test_response_error_summary_bad_json():
    assert ac._response_error_summary(_Resp(500, bad_json=True)) == ""
    assert ac._response_error_summary(
        _Resp(500, {"message": "top message"})) == "top message"
    assert ac._response_error_summary(_Resp(500, ["x"])) == ""


def test_extract_answer_variants():
    assert ac._extract_answer({"choices": [{"text": "t1"}]}) == "t1"
    assert ac._extract_answer({"content": "c1"}) == "c1"
    with pytest.raises(RuntimeError):
        ac._extract_answer({})
    with pytest.raises(RuntimeError):
        ac._extract_answer("not-a-dict")


# ------------------------------------------------------------ 実行と API の端ケース

def test_run_consultation_unknown_id_is_noop(db):
    ac.run_consultation(999999)  # 例外にならず、レコードも作らない
    assert db.execute(
        "SELECT count(*) AS n FROM ai_consultations").fetchone()["n"] == 0


def test_run_consultation_missing_connection_marks_failed(db):
    row = db.execute(
        "INSERT INTO ai_consultations(code, skill_markdown, connection_id,"
        " context, status) VALUES (%s, '本文', 999999, '文脈', 'running')"
        " RETURNING id", (CODE,)).fetchone()
    db.commit()
    ac.run_consultation(row["id"])
    done = db.execute(
        "SELECT * FROM ai_consultations WHERE id = %s",
        (row["id"],)).fetchone()
    assert done["status"] == "failed"
    assert "モデル接続" in done["error"]


def test_list_without_code_and_unknown_get_delete(client, db):
    r = client.get("/api/v1/ai-consultations")
    assert r.status_code == 200 and r.json() == []
    assert client.get("/api/v1/ai-consultations/999999").status_code == 404
    assert client.delete(
        "/api/v1/ai-consultations/999999").status_code == 404


def test_history_rows_fragment_without_consultations(client, db):
    db.execute(
        "INSERT INTO stocks(code, name, market) VALUES (%s, '行銘柄',"
        " '東証')", (CODE,))
    db.commit()
    r = client.get(f"/stocks/{CODE}/ai-consultations/rows")
    assert r.status_code == 200
    assert "相談履歴はまだありません" in r.text


def test_request_text_fallbacks():
    assert _request_text(ConsultationIn(request="r", wish="w")) == "r"
    assert _request_text(ConsultationIn(wish="w")) == "w"
    assert _request_text(ConsultationIn(user_request="u")) == "u"
    assert _request_text(ConsultationIn()) == ""


def test_consultation_display_falls_back_to_code_when_stock_missing(db):
    row = db.execute(
        "INSERT INTO ai_consultations(code, skill_name, status)"
        " VALUES (%s, 's', 'failed') RETURNING id", ("7777",)).fetchone()
    db.commit()
    d = ac.load_consultation_display(db, row["id"])
    assert d["stock_name"] == "7777"
    assert d["status_label"] == "失敗"
    assert ac.load_consultation_display(db, 999999) is None


# ------------------------------------------------- レビュー修正の回帰防止

def test_context_holding_includes_total_line(db):
    db.execute(
        "INSERT INTO stocks(code, name, market) VALUES (%s, '合計銘柄',"
        " '東証')", (CODE,))
    db.execute(
        "INSERT INTO daily_snapshots(code, snap_date, close_price)"
        " VALUES (%s, '2026-12-01', 1000)", (CODE,))
    db.execute(
        "INSERT INTO holdings(code, account_type, avg_price, shares,"
        " broker) VALUES (%s, '特定', 800, 100, 'A社')", (CODE,))
    db.execute(
        "INSERT INTO holdings(code, account_type, avg_price, shares,"
        " broker) VALUES (%s, 'NISA', 900, 50, 'B社')", (CODE,))
    db.commit()
    ctx = actx.build_context(db, CODE)
    assert "合計" in ctx
    assert "150株" in ctx
    assert "150,000円" in ctx  # 評価額合計 1,000円×150株
    assert "25,000円" in ctx  # 損益合計 200×100 + 100×50


def test_context_benefit_includes_yields(db):
    db.execute(
        "INSERT INTO stocks(code, name, market) VALUES (%s, '利回り銘柄',"
        " '東証')", (CODE,))
    db.execute(
        "INSERT INTO daily_snapshots(code, snap_date, close_price)"
        " VALUES (%s, '2026-12-01', 1000)", (CODE,))
    db.execute(
        "INSERT INTO holdings(code, account_type, avg_price, shares)"
        " VALUES (%s, '特定', 800, 100)", (CODE,))
    db.execute(
        "INSERT INTO dividend_benefits(code, dividend_forecast,"
        " dividend_auto) VALUES (%s, 40, 40)", (CODE,))
    db.execute(
        "INSERT INTO benefits(code, benefit_status, benefit_value)"
        " VALUES (%s, 'あり', 5000)", (CODE,))
    db.commit()
    ctx = actx.build_context(db, CODE)
    assert "配当利回り: 4.00%" in ctx  # 40 ÷ 1,000
    # 優待込み: (40×100 + 5,000) ÷ (1,000×100)
    assert "優待込み利回り: 9.00%" in ctx


def test_context_benefit_only_stock_includes_yb_yield(db):
    # 配当データが無い「優待のみ」銘柄でも、詳細画面（Issue #327 の
    # 統一式、配当0として計算）と同じ優待込み利回りが文脈に出ること。
    db.execute(
        "INSERT INTO stocks(code, name, market) VALUES (%s, '優待のみ銘柄',"
        " '東証')", (CODE,))
    db.execute(
        "INSERT INTO daily_snapshots(code, snap_date, close_price)"
        " VALUES (%s, '2026-12-01', 1000)", (CODE,))
    db.execute(
        "INSERT INTO holdings(code, account_type, avg_price, shares)"
        " VALUES (%s, '特定', 800, 100)", (CODE,))
    db.execute(
        "INSERT INTO benefits(code, benefit_status, benefit_value)"
        " VALUES (%s, 'あり', 5000)", (CODE,))
    db.commit()
    ctx = actx.build_context(db, CODE)
    # 優待込み: (0×100 + 5,000) ÷ (1,000×100)
    assert "優待込み利回り: 5.00%" in ctx


def test_finish_failed_logs_error_when_db_fails(monkeypatch):
    calls = []

    def _boom():
        raise RuntimeError("db down")

    monkeypatch.setattr(ac, "db", _boom)
    monkeypatch.setattr(
        ac, "emit_event",
        lambda event, severity="INFO", **attrs: calls.append(
            (event, severity, attrs)))
    ac._finish_failed(123, "reason-x", 1.0)  # 例外は伝播しない
    assert calls, "失敗確定の失敗がログに残っていません"
    assert any(sev == "ERROR" for _ev, sev, _a in calls)
