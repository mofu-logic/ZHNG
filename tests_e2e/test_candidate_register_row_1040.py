"""Issue #1040・#1048: 候補登録フォームの配置と高さ。

利用者原文:「購入候補の銘柄登録なのだけれど、保有銘柄の
インポートの右側に移動させたい。後、高さを高い方に揃えたい。」

期待する振る舞い:

- 「すべて」モード（/stocks/all）では「株式」見出しの下、
  フィルタの上の同じ行に、左から「保有銘柄の追加」
  「保有銘柄のインポート」「銘柄コード入力＋候補に登録＋
  プレビュー」が並ぶ。
- #1059（案B）でラベルを横並びにし、行全体を標準段33pxに
  収める。3ボタンの高さと上端・下端がそろい、入力欄は
  小段24pxのまま行の中央に置く。
- プレビュー表示は行の中に収まる。
- 候補登録は従来どおり完了まで通る（名前解決で有効化、
  登録後の行差し替え、フォーム初期化）。
- 購入候補モード（#1048）でも候補登録フォームは「株式」
  見出しの下、フィルタの上の主アクション行に置く（保有銘柄の
  追加／インポートは無く、行の中は登録フォームだけ）。ボタン
  高さはすべてモードと同じく標準段33pxに揃え、登録は従来
  どおり完了まで通る。
"""
from playwright.sync_api import expect

from helpers import dialog_ok

TOLERANCE_PX = 2


def _box(page, selector):
    box = page.locator(selector).first.bounding_box()
    assert box is not None, selector
    return box


def _assert_same_top_bottom(boxes, label):
    tops = [b["y"] for b in boxes]
    bottoms = [b["y"] + b["height"] for b in boxes]
    heights = [b["height"] for b in boxes]
    assert max(tops) - min(tops) <= TOLERANCE_PX, (label, boxes)
    assert max(bottoms) - min(bottoms) <= TOLERANCE_PX, (label, boxes)
    assert max(heights) - min(heights) <= TOLERANCE_PX, (label, boxes)


def test_all_mode_candidate_form_right_of_import_same_height(
        page, app_server):
    page.goto(app_server + "/stocks/all")
    heading = page.locator("main h2", has_text="株式").first
    expect(heading).to_be_visible()
    expect(page.locator("#candidate-form")).to_be_visible()

    heading_box = heading.bounding_box()
    add_box = _box(page, "#holding-add-open")
    import_box = _box(page, "#holding-import-open")
    form_box = _box(page, "#candidate-form")
    code_box = _box(page, "#candidate-code")
    submit_box = _box(page, "#candidate-submit")
    filters_box = _box(page, "main .filters")

    # 行は「株式」見出しの下、フィルタの上。
    assert heading_box["y"] + heading_box["height"] <= add_box["y"] + \
        TOLERANCE_PX
    assert add_box["y"] + add_box["height"] <= filters_box["y"] + \
        TOLERANCE_PX
    # 左から追加・インポート・候補登録フォーム（入力欄）の順で、
    # 候補登録フォームはインポートボタンの右にある。
    assert add_box["x"] + add_box["width"] <= import_box["x"] + \
        TOLERANCE_PX
    assert import_box["x"] + import_box["width"] <= form_box["x"] + \
        TOLERANCE_PX
    assert import_box["x"] + import_box["width"] <= code_box["x"] + \
        TOLERANCE_PX
    assert code_box["x"] + code_box["width"] <= submit_box["x"] + \
        TOLERANCE_PX
    # 3ボタンの高さ・上端・下端がそろい、フォームの高さに合う。
    _assert_same_top_bottom(
        [add_box, import_box, submit_box], "3ボタン")
    _assert_same_top_bottom(
        [add_box, form_box], "ボタンと候補登録フォーム")
    # 入力欄は小段のままボタンより背が低く、中心がそろう。
    # ラベルは入力欄の左に横並びで1行に収まる（#1059）。
    assert code_box["height"] < submit_box["height"] - TOLERANCE_PX
    assert abs((code_box["y"] + code_box["height"] / 2)
               - (submit_box["y"] + submit_box["height"] / 2)) \
        <= TOLERANCE_PX
    assert abs(submit_box["height"] - 33) <= TOLERANCE_PX

    # 登録が従来どおり完了まで通る。プレビューは行の中に収まる。
    expect(page.locator("#stock-all tbody tr")).to_have_count(3)
    page.locator("#candidate-code").fill("4444")
    expect(page.locator("#candidate-preview")).to_contain_text(
        "ノート工業")
    expect(page.locator("#candidate-submit")).to_be_enabled()
    preview_box = _box(page, "#candidate-preview")
    submit_box = _box(page, "#candidate-submit")
    assert preview_box["x"] >= submit_box["x"] + submit_box["width"] \
        - TOLERANCE_PX
    assert preview_box["y"] >= submit_box["y"] - TOLERANCE_PX
    assert preview_box["y"] + preview_box["height"] <= \
        submit_box["y"] + submit_box["height"] + TOLERANCE_PX
    # プレビューが出ても3ボタンの高さ・上端・下端はそろったまま。
    _assert_same_top_bottom(
        [_box(page, "#holding-add-open"),
         _box(page, "#holding-import-open"), submit_box],
        "プレビュー表示中の3ボタン")

    page.locator("#candidate-submit").click()
    dialog_ok(page).click()
    expect(page.locator("#stock-all tbody tr")).to_have_count(4)
    expect(page.locator("#stock-all tbody")).to_contain_text("4444")
    expect(page.locator("#candidate-code")).to_have_value("")
    expect(page.locator("#candidate-submit")).to_be_disabled()


def test_candidates_mode_candidate_form_same_row_same_height(
        page, app_server):
    page.goto(app_server + "/stocks/candidates")
    heading = page.locator("main h2", has_text="株式").first
    expect(heading).to_be_visible()
    expect(page.locator("#candidate-form")).to_be_visible()
    assert page.locator("#holding-import-open").count() == 0

    heading_box = heading.bounding_box()
    row_box = _box(page, "main .action-row-10")
    form_box = _box(page, "#candidate-form")
    code_box = _box(page, "#candidate-code")
    submit_box = _box(page, "#candidate-submit")
    filters_box = _box(page, "main .filters")
    # 行は「株式」見出しの下、フィルタの上。行の中は登録
    # フォームだけで、入力欄の右にボタンが並ぶ。
    assert heading_box["y"] + heading_box["height"] <= row_box["y"] + \
        TOLERANCE_PX
    assert row_box["y"] + row_box["height"] <= filters_box["y"] + \
        TOLERANCE_PX
    assert code_box["x"] + code_box["width"] <= submit_box["x"] + \
        TOLERANCE_PX
    # ボタンの高さ・上端・下端はフォームにそろう。
    _assert_same_top_bottom([form_box, submit_box], "フォームとボタン")
    _assert_same_top_bottom([row_box, submit_box], "行とボタン")
    # 入力欄は小段のままボタンより背が低く、中心がそろう。
    # ラベルは入力欄の左に横並びで1行に収まる（#1059）。
    assert code_box["height"] < submit_box["height"] - TOLERANCE_PX
    assert abs((code_box["y"] + code_box["height"] / 2)
               - (submit_box["y"] + submit_box["height"] / 2)) \
        <= TOLERANCE_PX
    assert abs(submit_box["height"] - 33) <= TOLERANCE_PX

    # 登録が従来どおり完了まで通る。プレビューは行の中に収まる。
    expect(page.locator("#candidates tbody tr")).to_have_count(0)
    page.locator("#candidate-code").fill("4444")
    expect(page.locator("#candidate-preview")).to_contain_text(
        "ノート工業")
    expect(page.locator("#candidate-submit")).to_be_enabled()
    preview_box = _box(page, "#candidate-preview")
    submit_box = _box(page, "#candidate-submit")
    assert preview_box["x"] >= submit_box["x"] + submit_box["width"] \
        - TOLERANCE_PX
    assert preview_box["y"] >= submit_box["y"] - TOLERANCE_PX
    assert preview_box["y"] + preview_box["height"] <= \
        submit_box["y"] + submit_box["height"] + TOLERANCE_PX
    _assert_same_top_bottom(
        [_box(page, "#candidate-form"), submit_box],
        "プレビュー表示中のフォームとボタン")

    page.locator("#candidate-submit").click()
    dialog_ok(page).click()
    expect(page.locator("#candidates tbody tr")).to_have_count(1)
    expect(page.locator("#candidates tbody")).to_contain_text("4444")
    expect(page.locator("#candidate-code")).to_have_value("")
    expect(page.locator("#candidate-submit")).to_be_disabled()
