"""Issue #258: 保有イベントのフィルタのクライアント側化（E2E）。

配当・優待マスタ（#252）と同じく、フィルタ変更で再読み込みなしに
行が絞られ、件数表示が連動することを実ブラウザで確認する。

シード（tests_e2e/conftest.py の最小シードに追加投入する）:
- 1111 特定 テスト証券: 基点 100株（2026-01-10）と買い +50株
  （2026-01-11）の2件
- 2222 特定 他証券: 基点 200株（2026-02-10）
- 2222 NISA 他証券: 基点 70株（2026-02-11）
合計4件が全件描画される。

初期状態（銘柄未選択）では「銘柄を選択してください。」の案内が出て
行は1件も見えず、件数表示は「0 件表示」になる。証券会社・口座区分の
未指定（「（指定しない）」）は条件に含めない。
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


def _visible_row_texts(page):
    rows = page.locator(EVENT_ROWS)
    texts = []
    for i in range(rows.count()):
        row = rows.nth(i)
        if row.is_visible():
            texts.append(row.inner_text())
    return texts


def _select(page, name, value):
    page.locator(f"select[name='{name}']").select_option(value)


def test_holding_events_filter_without_reload(page, app_server, db_url):
    _add_holding_events(db_url)
    page.goto(app_server + "/holding-events")

    # 全件（4件）が HTML に描画され、初期状態では1件も見えない。
    expect(page.locator(EVENT_ROWS)).to_have_count(4)
    assert _visible_row_texts(page) == []
    expect(page.get_by_text("銘柄を選択してください。")).to_be_visible()
    expect(page.locator(".fcount")).to_contain_text("0 件表示")

    # 再読み込みが起きていないことの目印（JS の状態が保たれる）。
    page.evaluate("window.__no_reload_marker = 42")
    url_before = page.url

    # 銘柄を選ぶと、その銘柄の全キーの行だけが見える。
    _select(page, "code", "1111")
    visible = _visible_row_texts(page)
    assert len(visible) == 2, visible
    assert all("1111" in t or "テスト証券" in t for t in visible)
    expect(page.locator(".fcount")).to_contain_text("2 件表示")
    assert page.url == url_before
    assert page.evaluate("window.__no_reload_marker") == 42

    # 証券会社でさらに絞る: 1111 に他証券の行は無いため 0 件。
    _select(page, "broker", BROKER_B)
    assert _visible_row_texts(page) == []
    expect(page.locator(".fcount")).to_contain_text("0 件表示")

    # 証券会社を未指定に戻すと条件から外れ、2件に戻る。
    _select(page, "broker", "")
    assert len(_visible_row_texts(page)) == 2
    expect(page.locator(".fcount")).to_contain_text("2 件表示")

    # 口座区分で絞る: 1111 は特定だけなので NISA では 0 件、
    # 未指定に戻すと 2 件。
    _select(page, "account_type", "NISA")
    assert _visible_row_texts(page) == []
    _select(page, "account_type", "")
    assert len(_visible_row_texts(page)) == 2

    # 銘柄を切り替えると表示が切り替わり、目印は残ったまま。
    _select(page, "code", "2222")
    visible = _visible_row_texts(page)
    assert len(visible) == 2, visible
    expect(page.locator(".fcount")).to_contain_text("2 件表示")
    _select(page, "account_type", "NISA")
    visible = _visible_row_texts(page)
    assert len(visible) == 1, visible
    assert "70株" in visible[0]
    expect(page.locator(".fcount")).to_contain_text("1 件表示")
    assert page.url == url_before
    assert page.evaluate("window.__no_reload_marker") == 42


def test_holding_events_clearing_code_returns_to_prompt(
        page, app_server, db_url):
    _add_holding_events(db_url)
    page.goto(app_server + "/holding-events")
    page.evaluate("window.__no_reload_marker = 7")
    _select(page, "code", "1111")
    assert len(_visible_row_texts(page)) == 2
    # 銘柄を未選択に戻すと案内が出て行は見えなくなる（再読み込みなし）。
    _select(page, "code", "")
    assert _visible_row_texts(page) == []
    expect(page.get_by_text("銘柄を選択してください。")).to_be_visible()
    expect(page.locator(".fcount")).to_contain_text("0 件表示")
    assert page.evaluate("window.__no_reload_marker") == 7
