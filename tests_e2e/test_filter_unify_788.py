"""Issue #788 束4: 数値フィルタ2行1枠への統一（E2Eスモーク）。

保有銘柄一覧で利回り3枠（取得／配当／優待込み）をANDで効かせ、
保存・復元・クリアまで実ブラウザで通す。購入候補で数値フィルタ
4項目を操作し、クリアで初期状態へ戻ることも通す。

シード（tests_e2e/conftest.py）: 1111（取得5.0%・配当4.0%・
優待込み9.0%）／2222（取得2.0%・配当1.875%）／3333（配当予想
なし）。
"""
import psycopg
from playwright.sync_api import expect

ROWS = "#holdings tbody tr"


def _codes(page):
    return page.locator("#holdings tbody tr td.code").all_inner_texts()


def test_holdings_yield_frames_and_saved_and_cleared(page, app_server):
    page.goto(app_server + "/")
    expect(page.locator(ROWS)).to_have_count(3)
    # 改行: 利回り枠は損益より下の行にある。
    pnl_box = page.locator("#f-pnl").bounding_box()
    ybuy_box = page.locator("#f-ybuy-max").bounding_box()
    assert ybuy_box["y"] > pnl_box["y"] + pnl_box["height"]
    # 種別セレクトは無い。
    assert page.locator("#f-yield-type").count() == 0

    # 取得下限だけでは1111のみ。
    page.locator("#f-ybuy-min").fill("4")
    expect(page.locator(ROWS)).to_have_count(1)
    assert _codes(page) == ["1111"]

    # 配当上限を足すとANDで0件になる。
    page.locator("#f-ynow-max").fill("3")
    expect(page.locator(ROWS)).to_have_count(0)

    # 上限を消し、優待込み下限を足すと1111に戻る。
    page.locator("#f-ynow-max").fill("")
    page.locator("#f-ybnow-min").fill("5")
    expect(page.locator(ROWS)).to_have_count(1)
    assert _codes(page) == ["1111"]

    # 再読み込みで入力欄と絞り込み結果が復元される（新しい形で保存）。
    page.reload()
    expect(page.locator("#f-ybuy-min")).to_have_value("4")
    expect(page.locator("#f-ybnow-min")).to_have_value("5")
    expect(page.locator(ROWS)).to_have_count(1)

    # クリアで保存も消え、初期状態に戻る。
    page.locator("#f-clear").click()
    expect(page.locator(ROWS)).to_have_count(3)
    page.reload()
    expect(page.locator("#f-ybuy-min")).to_have_value("")
    expect(page.locator("#f-ybnow-min")).to_have_value("")
    expect(page.locator(ROWS)).to_have_count(3)


def test_candidates_numeric_frames_and_clear(page, app_server, db_url):
    with psycopg.connect(db_url) as conn:
        conn.execute(
            "INSERT INTO candidates(code) VALUES ('1111'), ('2222')")
        conn.commit()
    page.goto(app_server + "/candidates")
    expect(page.locator("#candidates tbody tr")).to_have_count(2)
    # 改行: 数値フィルタ群は優先度より下の行にある。
    priority_box = page.locator("#cf-priority").bounding_box()
    yield_box = page.locator("#cf-yield-max").bounding_box()
    assert yield_box["y"] > priority_box["y"] + priority_box["height"]

    # 配当利回り下限（1111は4.0%、2222は1.875%）。
    page.locator("#cf-yield-min").fill("3")
    expect(page.locator("#candidates tbody tr")).to_have_count(1)

    # 再読み込みで復元される（キーは従来どおり）。
    page.reload()
    expect(page.locator("#cf-yield-min")).to_have_value("3")
    expect(page.locator("#candidates tbody tr")).to_have_count(1)

    page.locator("#cf-clear").click()
    expect(page.locator("#candidates tbody tr")).to_have_count(2)
    for element_id in ("#cf-yield-min", "#cf-yield-max", "#cf-per-min",
                       "#cf-per-max", "#cf-pbr-min", "#cf-pbr-max",
                       "#cf-equity-min", "#cf-equity-max"):
        expect(page.locator(element_id)).to_have_value("")
