"""Issue #1031: 年間収入の「？」が見出しのすぐ隣に描画されること。

見出し行は flex で、「？」共通部品の margin-left: auto が効くと
右端へ寄る。描画座標で「年間収入 → ？ → 説明文」が見出し側に
gap（12px）だけ空けて並ぶことを固定する。
"""
from playwright.sync_api import expect


def test_income_help_next_to_heading(page, app_server):
    page.goto(app_server + "/assets")
    head = page.locator("#income-section .asset-section-head")
    heading = head.locator("h2")
    help_tip = head.locator(".help")
    note = head.locator(".note")
    expect(heading).to_have_text("年間収入")
    expect(note).to_have_text("公的年金以外の収入の基礎値（手取り額）")

    heading_box = heading.bounding_box()
    help_box = help_tip.bounding_box()
    note_box = note.bounding_box()
    assert heading_box and help_box and note_box
    # 見出しの右端から gap 分だけ空けて「？」が並ぶ（右端寄せでない）
    assert 0 <= help_box["x"] - (heading_box["x"] + heading_box["width"]) <= 20
    # 説明文は「？」の後に gap 分だけ空けて続く
    assert 0 <= note_box["x"] - (help_box["x"] + help_box["width"]) <= 20
    # 3要素が同じ行に並ぶ（縦方向に重なる）
    assert help_box["y"] < heading_box["y"] + heading_box["height"]
    assert heading_box["y"] < help_box["y"] + help_box["height"]
