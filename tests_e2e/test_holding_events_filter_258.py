"""Issue #258 仕様変更: 保有イベントのサーバ側フィルタ（E2E）。

設計原則（2026-12-05）により、絞り込みはサーバ側（DB）で行い、
フィルタ変更でページ全体を再読み込みせず、サーバから返った
行で表部分だけを差し替えることを実ブラウザで確認する。

シード（tests_e2e/conftest.py の最小シードに追加投入する）:
- 1111 特定 テスト証券: 基点 100株（2026-01-10）と買い +50株
  （2026-01-11）の2件
- 2222 特定 他証券: 基点 200株（2026-02-10）
- 2222 NISA 他証券: 基点 70株（2026-02-11）
サーバが返すのは条件に合う行だけなので、表の行数そのものが
絞り込み結果になる（全件が DOM にある前提ではない）。

初期状態（銘柄未選択）では行は1件も描画されず、
「銘柄を選択してください。」の案内が出て、件数表示は
「データ数：0件」になる。証券会社・口座区分の未指定
（「（指定しない）」）は条件に含めない。

行は非同期に差し替わるため、行数・件数の確認は Playwright の
自動待機（expect の to_have_count／to_contain_text）で行う。
"""
import psycopg
from playwright.sync_api import expect

EVENT_ROWS = "table tbody tr"
BROKER_A = "テスト証券"
BROKER_B = "他証券"


def _add_holding_events(db_url):
    with psycopg.connect(db_url) as conn:
        conn.execute(
            "INSERT INTO holding_events"
            " (code, account_type, broker, kind, source_type,"
            "  event_date, abs_shares, abs_avg_price) VALUES"
            " ('1111', '特定', %s, 'baseline', 'manual',"
            "  DATE '2026-01-10', 100, 800),"
            " ('2222', '特定', %s, 'baseline', 'manual',"
            "  DATE '2026-02-10', 200, 1500),"
            " ('2222', 'NISA', %s, 'baseline', 'manual',"
            "  DATE '2026-02-11', 70, 1500)",
            (BROKER_A, BROKER_B, BROKER_B),
        )
        conn.execute(
            "INSERT INTO holding_events"
            " (code, account_type, broker, kind, source_type,"
            "  event_date, delta_shares, price) VALUES"
            " ('1111', '特定', %s, 'buy', 'buy_lot',"
            "  DATE '2026-01-11', 50, 1000)",
            (BROKER_A,),
        )
        conn.commit()


def _row_texts(page):
    rows = page.locator(EVENT_ROWS)
    return [rows.nth(i).inner_text() for i in range(rows.count())]


def _select(page, name, value):
    page.locator(f"select[name='{name}']").select_option(value)


def _expect_rows(page, count):
    # 行は非同期に差し替わるため、行数が期待値になるまで待つ。
    expect(page.locator(EVENT_ROWS)).to_have_count(count)
    expect(page.locator(".fcount")).to_contain_text(f"データ数：{count}件")
    return _row_texts(page)


def test_holding_events_filter_without_reload(page, app_server, db_url):
    _add_holding_events(db_url)
    page.goto(app_server + "/holding-events")

    # 初期状態: 行は描画されず、案内と「データ数：0件」だけが出る。
    expect(page.locator(EVENT_ROWS)).to_have_count(0)
    expect(page.get_by_text("銘柄を選択してください。")).to_be_visible()
    expect(page.locator(".fcount")).to_contain_text("データ数：0件")

    # 再読み込みが起きていないことの目印（JS の状態が保たれる）。
    page.evaluate("window.__no_reload_marker = 42")
    url_before = page.url

    # 銘柄を選ぶと、その銘柄の全キーの行だけが差し替わって入る。
    _select(page, "code", "1111")
    visible = _expect_rows(page, 2)
    assert all("テスト証券" in t for t in visible), visible
    expect(page.get_by_text("銘柄を選択してください。")).to_be_hidden()
    assert page.url == url_before
    assert page.evaluate("window.__no_reload_marker") == 42

    # 証券会社でさらに絞る: 1111 に他証券の行は無いため 0 件。
    _select(page, "broker", BROKER_B)
    _expect_rows(page, 0)

    # 証券会社を未指定に戻すと条件から外れ、2件に戻る。
    _select(page, "broker", "")
    _expect_rows(page, 2)

    # 口座区分で絞る: 1111 は特定だけなので NISA では 0 件、
    # 未指定に戻すと 2 件。
    _select(page, "account_type", "NISA")
    _expect_rows(page, 0)
    _select(page, "account_type", "")
    _expect_rows(page, 2)

    # 銘柄を切り替えると表示が切り替わり、目印は残ったまま。
    _select(page, "code", "2222")
    _expect_rows(page, 2)
    _select(page, "account_type", "NISA")
    visible = _expect_rows(page, 1)
    assert "70株" in visible[0], visible
    assert page.url == url_before
    assert page.evaluate("window.__no_reload_marker") == 42


def test_holding_events_clearing_code_returns_to_prompt(
        page, app_server, db_url):
    _add_holding_events(db_url)
    page.goto(app_server + "/holding-events")
    page.evaluate("window.__no_reload_marker = 7")
    _select(page, "code", "1111")
    _expect_rows(page, 2)
    # 銘柄を未選択に戻すと行が無くなり案内表示に戻る（再読み込みなし）。
    _select(page, "code", "")
    _expect_rows(page, 0)
    expect(page.get_by_text("銘柄を選択してください。")).to_be_visible()
    assert page.evaluate("window.__no_reload_marker") == 7


# ------------------------------------------------------------ 競合の回帰
# 要対応-1（レビュー所見）: 送信中の fetch の応答が、選択が変わった
# 後に届いて現在の表示を上書きする競合を固定する。
# 実リクエストは即時に開始し、応答の返却だけをテストが解放する
# まで保留するラッパに差し替える（遅い応答の到着を再現する）。
# ラッパは AbortSignal を尊重し、中断されたら実 fetch と同様に
# AbortError で拒否する。

_HOLD_FETCH_JS = """
window.__heReleaseHeld = null;
window.__heReleasedHeld = false;
window.__heHoldNextFetch = true;
(() => {
  const origFetch = window.fetch;
  window.fetch = (...args) => {
    const real = origFetch(...args);
    if (!window.__heHoldNextFetch) return real;
    window.__heHoldNextFetch = false;
    const signal = args[1] && args[1].signal;
    return real.then(res => new Promise((resolve, reject) => {
      if (window.__heReleasedHeld) { resolve(res); return; }
      window.__heReleaseHeld = () => resolve(res);
      if (signal) {
        signal.addEventListener('abort', () => {
          const e = new Error('aborted');
          e.name = 'AbortError';
          reject(e);
        });
      }
    }));
  };
})();
"""


def _install_held_fetch(page):
    page.evaluate(_HOLD_FETCH_JS)


def _release_held_fetch(page):
    page.evaluate(
        "window.__heReleasedHeld = true;"
        " window.__heReleaseHeld && window.__heReleaseHeld()")


def test_holding_events_stale_response_after_clearing_code(
        page, app_server, db_url):
    _add_holding_events(db_url)
    page.goto(app_server + "/holding-events")
    _install_held_fetch(page)
    # 銘柄を選ぶ（リクエスト送信中、応答は保留される）。
    _select(page, "code", "1111")
    # 応答が届く前に銘柄を未選択に戻す: 行0件・案内表示になる。
    _select(page, "code", "")
    _expect_rows(page, 0)
    expect(page.get_by_text("銘柄を選択してください。")).to_be_visible()
    # 保留した（古い）応答を解放し、遅れて届いても書き戻されない。
    _release_held_fetch(page)
    page.wait_for_timeout(800)
    rows = page.locator(EVENT_ROWS).count()
    count_text = page.locator(".fcount").inner_text()
    prompt_visible = page.get_by_text(
        "銘柄を選択してください。").is_visible()
    print(
        f"RESULT rows={rows} count={count_text!r} "
        f"prompt_visible={prompt_visible}")
    assert rows == 0, f"銘柄未選択なのに行が残った: rows={rows}"
    assert count_text == "データ数：0件", count_text
    assert prompt_visible


def test_holding_events_stale_response_after_switching_code(
        page, app_server, db_url):
    _add_holding_events(db_url)
    page.goto(app_server + "/holding-events")
    _install_held_fetch(page)
    # 銘柄A（1111）を選ぶ（応答は保留される）。
    _select(page, "code", "1111")
    # 応答が届く前に銘柄B（2222）へ切り替える: Bの応答が先に届く。
    _select(page, "code", "2222")
    visible = _expect_rows(page, 2)
    assert all("他証券" in t for t in visible), visible
    # 保留したAの応答を解放し、遅れて届いてもBの表示を上書きしない。
    _release_held_fetch(page)
    page.wait_for_timeout(800)
    visible = _row_texts(page)
    assert len(visible) == 2, visible
    assert all("他証券" in t for t in visible), visible
    expect(page.locator(".fcount")).to_contain_text("データ数：2件")
