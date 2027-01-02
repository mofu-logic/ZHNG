"""Issue #1054: 保有モードの追加・インポートボタンの寸法統一。

利用者原文:「保有と、購入候補、すべてで追加とインポートの
ボタンのサイズが異なっているので、合わせてほしい。保有の
ページのを変更して」

期待する振る舞い:

- 保有モード（/stocks/holdings）の「保有銘柄の追加」
  「保有銘柄のインポート」が、すべてモードの同じボタンおよび
  購入候補モードの「候補に登録」と同寸法（高さ・幅）になる。
  ボタン同士の間隔と左端の位置もすべてモードとそろう。
- #1059（案B）で全モードとも標準段33pxに統一されたため、
  高さは33pxでそろう。
- 優待モードには主アクション（追加・インポート）が無い。
- 投資信託の追加・インポートも標準段33pxで、主アクションと
  そろう（#1059）。
- 追加・インポートのダイアログは従来どおり開く。
"""
from playwright.sync_api import expect

TOLERANCE_PX = 2


def _box(page, selector):
    box = page.locator(selector).first.bounding_box()
    assert box is not None, selector
    return box


def _assert_same_size(a, b, label):
    assert abs(a["height"] - b["height"]) <= TOLERANCE_PX, (label, a, b)
    assert abs(a["width"] - b["width"]) <= TOLERANCE_PX, (label, a, b)


def test_holdings_buttons_same_size_as_other_modes(page, app_server):
    page.goto(app_server + "/stocks/all")
    all_add = _box(page, "#holding-add-open")
    all_import = _box(page, "#holding-import-open")
    all_trust_add = _box(page, "#trust-add-open")

    page.goto(app_server + "/stocks/candidates")
    cand_submit = _box(page, "#candidate-submit")
    cand_form = _box(page, "#candidate-form")

    page.goto(app_server + "/stocks/holdings")
    add = _box(page, "#holding-add-open")
    imp = _box(page, "#holding-import-open")
    trust_add = _box(page, "#trust-add-open")
    trust_import = _box(page, "#trust-import-open")

    # 高さ・幅がすべてモードの同じボタンとそろう。
    _assert_same_size(add, all_add, "追加ボタン（保有とすべて）")
    _assert_same_size(imp, all_import, "インポートボタン（保有とすべて）")
    # 高さは購入候補モードのボタン（フォームの高さ）ともそろう。
    assert abs(add["height"] - cand_submit["height"]) <= TOLERANCE_PX
    assert abs(add["height"] - cand_form["height"]) <= TOLERANCE_PX
    # 左端とボタン同士の間隔もすべてモードとそろう。
    assert abs(add["x"] - all_add["x"]) <= TOLERANCE_PX
    assert abs(imp["x"] - all_import["x"]) <= TOLERANCE_PX
    # 行の中で上端・下端がそろう。
    assert abs(add["y"] - imp["y"]) <= TOLERANCE_PX
    assert abs((add["y"] + add["height"])
               - (imp["y"] + imp["height"])) <= TOLERANCE_PX

    # 投資信託のボタンも標準段33pxで主アクションとそろう。
    assert abs(trust_add["height"] - all_trust_add["height"]) \
        <= TOLERANCE_PX
    assert abs(trust_add["height"] - add["height"]) <= TOLERANCE_PX
    assert abs(add["height"] - 33) <= TOLERANCE_PX
    assert abs(trust_import["height"] - trust_add["height"]) \
        <= TOLERANCE_PX

    # ダイアログが従来どおり開く。
    page.locator("#holding-add-open").click()
    expect(page.locator("#holding-add-dialog")).to_be_visible()
    page.keyboard.press("Escape")
    expect(page.locator("#holding-add-dialog")).to_be_hidden()
    page.locator("#holding-import-open").click()
    expect(page.locator("#holding-import-dialog")).to_be_visible()
    page.keyboard.press("Escape")
    expect(page.locator("#holding-import-dialog")).to_be_hidden()


def test_benefits_mode_has_no_main_action_buttons(page, app_server):
    page.goto(app_server + "/stocks/benefits")
    expect(page.locator("main h2", has_text="株式").first).to_be_visible()
    assert page.locator("#holding-add-open").count() == 0
    assert page.locator("#holding-import-open").count() == 0
    assert page.locator("#candidate-form").count() == 0
