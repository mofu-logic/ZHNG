"""Issue #739: 公式IR一覧が403のとき描画取得を試し、フラグで分岐する。

仕様:
- 静的取得が HTTP 403 のときだけ描画取得（ヘッドレスブラウザ）を
  試す。404／429など他のHTTPエラーでは描画取得へ進まない。
- 403→描画取得で成功したら、URLと一緒に
  ``ai_ir_list_urls.fetch_via_renderer`` フラグを立てて保存する。
  次回以降はフラグを見て最初から描画取得を使う（静的取得を試さない）。
- ブラウザでも403（HTTPエラー）なら取得失敗。エラーページの本文を
  成功扱いしない（page-renderer 側でも同じ）。
- URLが置き換わったら、新しいURLで成功したルートを記録し直す
  （静的成功ならフラグを下ろす）。置き換えが確認できない間は
  古いURLとフラグを残す。
- 静的抽出が短い場合の既存の描画取得フォールバック（#491）では
  フラグを立てない。

取得ルートの境界は ``web_fetch_with_fetch_route(url,
prefer_rendered=...) -> (本文, 次回ルート)`` で、次回ルートは
``"auto"``（静的取得から試す）か ``"renderer"``（最初から描画取得）。
実時刻・実ネットワークには依存しない。
"""
import types
from datetime import date, datetime, timezone

import httpx
import pytest

import app.core.ai_page_renderer as renderer
import app.core.ai_tools as ai_tools
from app.core import ai_ir_check as ir
from conftest import seed_settings, seed_stock_holding

TODAY = date(2026, 12, 25)
OLD_URL = "https://example.co.jp/ir/news/"
NEW_URL = "https://example.co.jp/ir/announcements/"
OLD_TIME = datetime(2026, 1, 1, tzinfo=timezone.utc)


def _http_error(status):
    return RuntimeError(f"取得できませんでした: HTTP {status}")


# ------------------------------------------------------------ DB側の土台

def _setup(db):
    seed_settings(db)
    seed_stock_holding(db, code="9999", name="テスト銘柄", shares=100)
    db.execute(
        "INSERT INTO ai_connections(name, endpoint, api_key, model,"
        " tools_enabled) VALUES ('接続A', 'http://model.invalid/v1',"
        " NULL, 'model-a', true)")
    db.execute("DELETE FROM ai_ir_list_urls")
    db.commit()


def _seed_saved(db, url=OLD_URL, failures=0, via_renderer=False):
    db.execute(
        "INSERT INTO ai_ir_list_urls(code, list_url, found_at,"
        " last_success_at, consecutive_failures, fetch_via_renderer)"
        " VALUES ('9999', %s, %s, %s, %s, %s)",
        (url, OLD_TIME, OLD_TIME, failures, via_renderer))
    db.commit()


def _saved(db):
    rows = db.execute(
        "SELECT * FROM ai_ir_list_urls WHERE code = '9999'").fetchall()
    db.commit()
    assert len(rows) == 1, f"保存行が1行ではありません: {rows}"
    return rows[0]


class _FakeStage1:
    def __init__(self, answers):
        self.answers = list(answers)
        self.calls = []

    def __call__(self, connection, messages):
        self.calls.append(messages)
        if not self.answers:
            raise AssertionError("想定外の1段目呼び出し")
        return self.answers.pop(0)


class _FakeRouteFetch:
    """取得ルート境界のフェイク。(URL, prefer_rendered) ごとに返す。"""

    def __init__(self, outcomes):
        self.outcomes = dict(outcomes)
        self.calls = []

    def __call__(self, url, prefer_rendered=False):
        self.calls.append((url, prefer_rendered))
        key = (url, prefer_rendered)
        if key not in self.outcomes:
            raise AssertionError(f"想定外の取得: {key}")
        outcome = self.outcomes[key]
        if isinstance(outcome, Exception):
            raise outcome
        return outcome


def _run_once(db, monkeypatch, stage1, fetch):
    monkeypatch.setattr(ir, "_run_stage1", stage1)
    monkeypatch.setattr(ir, "web_fetch_with_fetch_route", fetch)
    # PDF取得など従来境界が呼ばれたら分かるよう失敗させる
    monkeypatch.setattr(
        ir, "web_fetch",
        lambda url: (_ for _ in ()).throw(
            AssertionError(f"想定外のweb_fetch: {url}")))
    with ir.db() as conn:
        run = ir.start_ir_check(conn)
    ir.run_ir_check(run["id"], today=TODAY)
    with ir.db() as conn:
        return ir.latest_ir_check(conn)


def test_flag_column_is_boolean_not_null_default_false(db):
    _setup(db)
    column = db.execute(
        "SELECT data_type, is_nullable, column_default"
        " FROM information_schema.columns"
        " WHERE table_name = 'ai_ir_list_urls'"
        " AND column_name = 'fetch_via_renderer'").fetchone()
    db.commit()
    assert column is not None, "fetch_via_renderer カラムがありません"
    assert column["data_type"] == "boolean"
    assert column["is_nullable"] == "NO"
    db.execute(
        "INSERT INTO ai_ir_list_urls(code, list_url)"
        " VALUES ('9999', %s)", (OLD_URL,))
    db.commit()
    assert _saved(db)["fetch_via_renderer"] is False


def test_first_run_saves_url_with_renderer_flag(db, monkeypatch):
    """初回に403→描画取得で確認できたら、URLとフラグを一緒に保存。"""
    _setup(db)
    stage1 = _FakeStage1([f"特筆なし\n一覧URL：{OLD_URL}"])
    fetch = _FakeRouteFetch({
        (OLD_URL, False): ("描画取得したIR一覧の本文", "renderer")})
    latest = _run_once(db, monkeypatch, stage1, fetch)
    assert latest["status"] == "succeeded"
    row = _saved(db)
    assert row["list_url"] == OLD_URL
    assert row["fetch_via_renderer"] is True
    assert row["consecutive_failures"] == 0


def test_saved_flag_fetches_via_renderer_first(db, monkeypatch):
    """フラグが立っていたら最初から描画取得（静的取得を試さない）。"""
    _setup(db)
    _seed_saved(db, failures=1, via_renderer=True)
    stage1 = _FakeStage1(["特筆なし"])
    fetch = _FakeRouteFetch({
        (OLD_URL, True): ("描画取得したIR一覧の本文", "renderer")})
    latest = _run_once(db, monkeypatch, stage1, fetch)
    assert latest["status"] == "succeeded"
    assert fetch.calls == [(OLD_URL, True)]
    row = _saved(db)
    assert row["fetch_via_renderer"] is True
    assert row["consecutive_failures"] == 0
    assert row["last_success_at"] > OLD_TIME


def test_saved_auto_url_sets_flag_after_403_render(db, monkeypatch):
    """保存済みURLが新たに403→描画取得で成功したらフラグを立てる。"""
    _setup(db)
    _seed_saved(db, via_renderer=False)
    stage1 = _FakeStage1(["特筆なし"])
    fetch = _FakeRouteFetch({
        (OLD_URL, False): ("描画取得したIR一覧の本文", "renderer")})
    _run_once(db, monkeypatch, stage1, fetch)
    row = _saved(db)
    assert row["list_url"] == OLD_URL
    assert row["fetch_via_renderer"] is True
    assert row["found_at"] == OLD_TIME


def test_renderer_403_is_failure_and_keeps_flag(db, monkeypatch):
    """ブラウザでも403なら失敗。1回目は探し直さずフラグを残す。"""
    _setup(db)
    _seed_saved(db, via_renderer=True)
    stage1 = _FakeStage1([])
    fetch = _FakeRouteFetch({(OLD_URL, True): _http_error(403)})
    latest = _run_once(db, monkeypatch, stage1, fetch)
    assert stage1.calls == []
    assert len(latest["failures"]) == 1
    row = _saved(db)
    assert row["list_url"] == OLD_URL
    assert row["fetch_via_renderer"] is True
    assert row["consecutive_failures"] == 1
    assert row["last_success_at"] == OLD_TIME


def test_replacement_records_new_route_and_clears_flag(db, monkeypatch):
    """置き換え先が静的取得で成功したらフラグを下ろす。"""
    _setup(db)
    _seed_saved(db, failures=1, via_renderer=True)
    stage1 = _FakeStage1([f"特筆なし\n一覧URL：{NEW_URL}"])
    fetch = _FakeRouteFetch({
        (OLD_URL, True): _http_error(403),
        (NEW_URL, False): ("新しいIR一覧の本文", "auto"),
    })
    latest = _run_once(db, monkeypatch, stage1, fetch)
    assert latest["status"] == "succeeded"
    assert fetch.calls == [(OLD_URL, True), (NEW_URL, False)]
    row = _saved(db)
    assert row["list_url"] == NEW_URL
    assert row["fetch_via_renderer"] is False
    assert row["consecutive_failures"] == 0
    assert row["found_at"] > OLD_TIME


def test_unconfirmed_replacement_keeps_old_url_and_flag(db, monkeypatch):
    """置き換えが確認できない間は古いURLとフラグを残す。"""
    _setup(db)
    _seed_saved(db, failures=1, via_renderer=True)
    stage1 = _FakeStage1([f"特筆なし\n一覧URL：{NEW_URL}"])
    fetch = _FakeRouteFetch({
        (OLD_URL, True): _http_error(403),
        (NEW_URL, False): _http_error(403),
    })
    _run_once(db, monkeypatch, stage1, fetch)
    row = _saved(db)
    assert row["list_url"] == OLD_URL
    assert row["fetch_via_renderer"] is True
    assert row["consecutive_failures"] == 2
    assert row["found_at"] == OLD_TIME


# ------------------------------------------------------------ web_fetch側

def _install_static(monkeypatch, status=200, html="<html><body>本文</body></html>"):
    calls = []

    class FakeClient:
        def __init__(self, *a, **k):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

        def get(self, url, headers=None):
            calls.append(url)
            return httpx.Response(
                status, text=html,
                headers={"Content-Type": "text/html"},
                request=httpx.Request("GET", url))

    monkeypatch.setattr(ai_tools, "httpx",
                        types.SimpleNamespace(Client=FakeClient))
    monkeypatch.setattr(
        ai_tools, "getaddrinfo",
        lambda *a, **k: [(2, 1, 6, "", ("93.184.216.34", 443))])
    return calls


def _install_renderer(monkeypatch, outcome):
    calls = []

    def fake_render(url):
        calls.append(url)
        if isinstance(outcome, Exception):
            raise outcome
        return outcome

    monkeypatch.setattr(ai_tools, "_render_page_via_sidecar", fake_render)
    monkeypatch.setattr(ai_tools, "_renderer_enabled", lambda: True)
    return calls


def test_web_fetch_403_falls_back_to_renderer(monkeypatch):
    _install_static(monkeypatch, status=403)
    render_calls = _install_renderer(
        monkeypatch, ("描画取得したIR一覧の本文" * 10, "IR", []))
    text, route = ai_tools.web_fetch_with_fetch_route(
        "https://example.test/ir")
    assert "描画取得したIR一覧の本文" in text
    assert route == "renderer"
    assert render_calls == ["https://example.test/ir"]
    # モデル経由の通常取得でも同じく読める
    assert "描画取得したIR一覧の本文" in ai_tools.web_fetch(
        "https://example.test/ir")


@pytest.mark.parametrize("status", [404, 429, 500])
def test_web_fetch_non_403_does_not_render(monkeypatch, status):
    _install_static(monkeypatch, status=status)
    render_calls = _install_renderer(
        monkeypatch, ("描画本文", "IR", []))
    with pytest.raises(RuntimeError, match=f"HTTP {status}"):
        ai_tools.web_fetch_with_fetch_route("https://example.test/ir")
    assert render_calls == []


def test_web_fetch_403_renderer_failure_is_http_403(monkeypatch):
    """ブラウザでも403なら、元の403として失敗する。"""
    _install_static(monkeypatch, status=403)
    _install_renderer(
        monkeypatch,
        RuntimeError("描画取得サイドカーがエラーを返しました: HTTP 403"))
    with pytest.raises(RuntimeError, match="HTTP 403"):
        ai_tools.web_fetch_with_fetch_route("https://example.test/ir")


def test_web_fetch_403_without_renderer_raises(monkeypatch):
    _install_static(monkeypatch, status=403)
    monkeypatch.setattr(ai_tools, "_renderer_enabled", lambda: False)
    with pytest.raises(RuntimeError, match="HTTP 403"):
        ai_tools.web_fetch_with_fetch_route("https://example.test/ir")


def test_prefer_rendered_skips_static_fetch(monkeypatch):
    static_calls = _install_static(monkeypatch, status=403)
    render_calls = _install_renderer(
        monkeypatch, ("描画取得したIR一覧の本文" * 10, "IR", []))
    text, route = ai_tools.web_fetch_with_fetch_route(
        "https://example.test/ir", prefer_rendered=True)
    assert "描画取得したIR一覧の本文" in text
    assert route == "renderer"
    assert static_calls == []
    assert render_calls == ["https://example.test/ir"]


def test_prefer_rendered_403_is_failure(monkeypatch):
    _install_static(monkeypatch, status=200)
    _install_renderer(
        monkeypatch,
        RuntimeError("描画取得サイドカーがエラーを返しました: HTTP 403"))
    with pytest.raises(RuntimeError, match="HTTP 403"):
        ai_tools.web_fetch_with_fetch_route(
            "https://example.test/ir", prefer_rendered=True)


def test_short_static_render_keeps_auto_route(monkeypatch):
    """短い静的抽出の描画フォールバック（#491）ではフラグ対象にしない。"""
    _install_static(
        monkeypatch, status=200,
        html="<html><title>IR</title><body>短い</body></html>")
    _install_renderer(monkeypatch, ("描画後のIR一覧" * 100, "IR", []))
    text, route = ai_tools.web_fetch_with_fetch_route(
        "https://example.test/ir")
    assert "描画後のIR一覧" in text
    assert route == "auto"


def test_static_success_keeps_auto_route(monkeypatch):
    body = "十分に長い本文です。" * 200
    _install_static(
        monkeypatch, status=200,
        html=f"<html><body><p>{body}</p></body></html>")
    render_calls = _install_renderer(monkeypatch, ("描画本文", "IR", []))
    text, route = ai_tools.web_fetch_with_fetch_route(
        "https://example.test/ir")
    assert "十分に長い本文です" in text
    assert route == "auto"
    assert render_calls == []


# ------------------------------------------------------------ サイドカー側

def _load_server():
    import importlib.util
    import pathlib
    path = (pathlib.Path(__file__).parent.parent
            / "page-renderer" / "server.py")
    spec = importlib.util.spec_from_file_location("pr_server_739", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class _FakePage:
    url = "https://example.test/ir"

    def __init__(self, status):
        self.status = status

    def goto(self, url, wait_until=None, timeout=None):
        return types.SimpleNamespace(status=self.status)

    def wait_for_load_state(self, state, timeout=None):
        pass

    def title(self):
        return "IR"

    def inner_text(self, selector, timeout=None):
        return "エラーページの本文" if self.status >= 400 else "IR一覧の本文"

    def eval_on_selector_all(self, selector, script):
        return []


def _fake_playwright(status):
    page = _FakePage(status)
    context = types.SimpleNamespace(
        route=lambda *a, **k: None,
        route_web_socket=lambda *a, **k: None,
        new_page=lambda: page)
    browser = types.SimpleNamespace(
        new_context=lambda **k: context, close=lambda: None)
    playwright = types.SimpleNamespace(
        chromium=types.SimpleNamespace(launch=lambda **k: browser))

    class _CM:
        def __enter__(self):
            return playwright

        def __exit__(self, *exc):
            return False

    return lambda: _CM()


@pytest.mark.parametrize("status", [403, 404, 429, 500])
def test_renderer_http_error_page_is_not_success(status):
    server = _load_server()
    with pytest.raises(RuntimeError, match=f"HTTP {status}"):
        server._render_locked(
            "https://example.test/ir", _fake_playwright(status),
            "test-user-agent/1.0")


def test_renderer_http_success_page_returns_text():
    server = _load_server()
    text, title, links = server._render_locked(
        "https://example.test/ir", _fake_playwright(200),
        "test-user-agent/1.0")
    assert text == "IR一覧の本文"
    assert title == "IR"
    assert links == []


def test_renderer_client_surfaces_target_http_status(monkeypatch):
    """サイドカーが対象ページのHTTPステータスを返したら理由に含める。"""
    monkeypatch.setenv("PAGE_RENDERER_URL", "http://renderer.test")

    class FakeClient:
        def __init__(self, *a, **k):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

        def post(self, url, json=None):
            return httpx.Response(
                502, json={"error": "HTTP 403"},
                request=httpx.Request("POST", url))

    monkeypatch.setattr(renderer, "httpx",
                        types.SimpleNamespace(Client=FakeClient))
    with pytest.raises(RuntimeError, match="HTTP 403"):
        renderer.render_page_via_sidecar("https://example.test/ir")
