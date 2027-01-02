"""Issue #1059 主アクション33px統一とラジオボタン18px（描画実測）。

利用者原文:「A案はちょっと大きいね、銘柄コードと入力を2行に
したのが良くない感じ。C案は元のサイズと変わらない感じがする。
B案で行きたい」

期待する振る舞い:

- 保有／購入候補／すべての主アクション（保有銘柄の追加・
  保有銘柄のインポート・候補に登録）が標準段33pxでそろう。
- 候補登録フォームは「銘柄コード」ラベル横並びの1行に収まり、
  フォームの高さも33px。登録は従来どおり完了まで通る。
- 投資信託の追加・インポートも33pxで主アクションとそろう。
- ラジオボタンはチェックボックスと同じ18px、フィルタ内は16px。
"""
from playwright.sync_api import expect

from helpers import dialog_ok

TOLERANCE_PX = 2
STANDARD_PX = 33


def _box(page, selector):
    box = page.locator(selector).first.bounding_box()
    assert box is not None, selector
    return box


def _assert_height(box, expected, label):
    assert abs(box["height"] - expected) <= TOLERANCE_PX, (label, box)


def test_main_actions_are_standard_height_in_all_modes(
        page, app_server):
    page.goto(app_server + "/stocks/holdings")
    _assert_height(_box(page, "#holding-add-open"), STANDARD_PX,
                   "保有・追加")
    _assert_height(_box(page, "#holding-import-open"), STANDARD_PX,
                   "保有・インポート")
    _assert_height(_box(page, "#trust-add-open"), STANDARD_PX,
                   "保有・投資信託の追加")
    _assert_height(_box(page, "#trust-import-open"), STANDARD_PX,
                   "保有・投資信託のインポート")
    # フィルタ内のラジオボタンは16pxのまま。
    _assert_height(
        _box(page, 'input[name="f-policy-match"]'), 16,
        "フィルタ内ラジオ")

    page.goto(app_server + "/stocks/all")
    _assert_height(_box(page, "#holding-add-open"), STANDARD_PX,
                   "すべて・追加")
    _assert_height(_box(page, "#holding-import-open"), STANDARD_PX,
                   "すべて・インポート")
    _assert_height(_box(page, "#candidate-submit"), STANDARD_PX,
                   "すべて・候補に登録")
    _assert_height(_box(page, "#candidate-form"), STANDARD_PX,
                   "すべて・候補登録フォーム")
    _assert_height(_box(page, "#trust-add-open"), STANDARD_PX,
                   "すべて・投資信託の追加")

    page.goto(app_server + "/stocks/candidates")
    _assert_height(_box(page, "#candidate-submit"), STANDARD_PX,
                   "購入候補・候補に登録")
    form = _box(page, "#candidate-form")
    _assert_height(form, STANDARD_PX, "購入候補・候補登録フォーム")
    # ラベルは入力欄の左に横並びで、1行に収まる。
    label = _box(page, "#candidate-form label")
    code = _box(page, "#candidate-code")
    submit = _box(page, "#candidate-submit")
    assert label["x"] < code["x"]
    assert abs((label["y"] + label["height"] / 2)
               - (code["y"] + code["height"] / 2)) <= TOLERANCE_PX
    assert abs((code["y"] + code["height"] / 2)
               - (submit["y"] + submit["height"] / 2)) <= TOLERANCE_PX

    # 登録が従来どおり完了まで通る。
    expect(page.locator("#candidates tbody tr")).to_have_count(0)
    page.locator("#candidate-code").fill("4444")
    expect(page.locator("#candidate-preview")).to_contain_text(
        "ノート工業")
    expect(page.locator("#candidate-submit")).to_be_enabled()
    page.locator("#candidate-submit").click()
    dialog_ok(page).click()
    expect(page.locator("#candidates tbody tr")).to_have_count(1)
    expect(page.locator("#candidates tbody")).to_contain_text("4444")


def test_radio_matches_checkbox_size(page, app_server):
    page.goto(app_server + "/component-catalog")
    radio = _box(page, 'input[name="catalog-radio-sample"]')
    _assert_height(radio, 18, "ラジオボタン")
    assert abs(radio["width"] - 18) <= TOLERANCE_PX, radio
