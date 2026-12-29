"""Issue #838: 投資信託の説明文を「？」へ移す（案B）の操作スモーク。

実ブラウザで、見出しと「？」の横並び行が出ること、常時表示の
説明文が無いこと、ホバー／フォーカス／クリックで吹き出しが
開き、文言が句点の区切りで改行されることを確認する。
"""
from playwright.sync_api import expect

TIP = (
    "非上場の一般投資信託です。\n"
    "基準価額は自動取得せず、手入力かCSV取り込みで更新します。\n"
    "基準価額と平均取得額は1万口あたりの金額、"
    "分配金は毎月分配される額です。"
)


def _row(page):
    return page.locator(
        "div.pagehead:has(> h2:text-is(\"投資信託\"))")


def _popover(page):
    return page.locator("#tooltip-popover")


def _is_open(page):
    return _popover(page).evaluate(
        "el => el.matches(':popover-open')")


def test_trust_help_row_and_no_always_visible_note(page, app_server):
    page.goto(app_server + "/")
    row = _row(page)
    expect(row).to_have_count(1)
    heading = row.locator("h2")
    help_icon = row.locator(".help")
    expect(heading).to_be_visible()
    expect(help_icon).to_be_visible()
    expect(help_icon).to_have_text("?")
    assert help_icon.get_attribute("data-tip") == TIP
    # 常時表示の説明文は無い（吹き出しの中だけにある）
    expect(page.locator(
        ".note", has_text="非上場の一般投資信託です")
    ).to_have_count(0)
    # 案Bの形: 「？」は見出しの右に横並びで、縦位置は中央にそろう
    heading_box = heading.bounding_box()
    help_box = help_icon.bounding_box()
    assert help_box["x"] >= heading_box["x"] + heading_box["width"]
    heading_center = heading_box["y"] + heading_box["height"] / 2
    help_center = help_box["y"] + help_box["height"] / 2
    assert abs(help_center - heading_center) <= 2
    # 説明文1行分が消え、ボタンが見出し行のすぐ下に上がる
    row_box = row.bounding_box()
    add_box = page.locator("#trust-add-open").bounding_box()
    assert row_box["y"] + row_box["height"] <= add_box["y"]
    assert add_box["y"] - (row_box["y"] + row_box["height"]) <= 20


def test_trust_help_hover_focus_click_open(page, app_server):
    page.goto(app_server + "/")
    help_icon = _row(page).locator(".help")
    help_icon.scroll_into_view_if_needed()
    assert not _is_open(page)

    # ホバーで開き、句点改行の文言が出る。離れると閉じる
    help_icon.hover()
    expect(_popover(page)).to_be_visible()
    assert _is_open(page)
    assert _popover(page).evaluate(
        "el => el.textContent") == TIP
    assert _popover(page).evaluate(
        "el => getComputedStyle(el).whiteSpace") == "pre-line"
    page.mouse.move(0, 0)
    expect(_popover(page)).to_be_hidden()
    assert not _is_open(page)

    # フォーカスで開き、blur で閉じる
    help_icon.focus()
    expect(_popover(page)).to_be_visible()
    assert _popover(page).evaluate(
        "el => el.textContent") == TIP
    page.evaluate("() => document.activeElement.blur()")
    expect(_popover(page)).to_be_hidden()

    # クリックで開く
    help_icon.click()
    expect(_popover(page)).to_be_visible()
    assert _is_open(page)
    assert _popover(page).evaluate(
        "el => el.textContent") == TIP
