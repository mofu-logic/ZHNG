"""「？」ツールチップの Popover API 移行（#707）の実ブラウザ確認。

共有 popover（#tooltip-popover）がホバー／フォーカスで data-tip の
説明文を出し、離れる／blur／Esc で閉じること、配置が現行どおり
（アイコンの下8px・通常は右端揃え・tip-right は左端揃え、幅270px）
であること、部分更新で差し替わった要素でも動くことを固定する。
"""
from playwright.sync_api import expect


def _popover(page):
    return page.locator("#tooltip-popover")


def _is_open(page):
    return _popover(page).evaluate("el => el.matches(':popover-open')")


def test_hover_shows_and_leaving_hides(page, app_server):
    page.goto(app_server + "/component-catalog")
    help_icon = page.locator(".help").first
    tip = help_icon.get_attribute("data-tip")
    assert not _is_open(page)
    help_icon.hover()
    expect(_popover(page)).to_be_visible()
    assert _is_open(page)
    assert _popover(page).inner_text() == tip
    # 配置: アイコンの下8px、右端揃え、幅270px（現行の見た目）。
    icon_box = help_icon.bounding_box()
    pop_box = _popover(page).bounding_box()
    assert abs(pop_box["width"] - 270) <= 1
    assert abs(pop_box["y"] - (icon_box["y"] + icon_box["height"] + 8)) <= 1
    assert abs(
        (pop_box["x"] + pop_box["width"])
        - (icon_box["x"] + icon_box["width"])
    ) <= 1
    page.mouse.move(0, 0)
    expect(_popover(page)).to_be_hidden()
    assert not _is_open(page)


def test_focus_shows_esc_and_blur_hide(page, app_server):
    page.goto(app_server + "/component-catalog")
    help_icon = page.locator(".help").first
    help_icon.focus()
    expect(_popover(page)).to_be_visible()
    # Esc で閉じ、フォーカスが残っていても再表示しない。
    page.keyboard.press("Escape")
    expect(_popover(page)).to_be_hidden()
    page.wait_for_timeout(200)
    assert not _is_open(page)
    # blur して再フォーカスすればまた出る。
    page.evaluate("() => document.activeElement.blur()")
    help_icon.focus()
    expect(_popover(page)).to_be_visible()
    page.evaluate("() => document.activeElement.blur()")
    expect(_popover(page)).to_be_hidden()


def test_tip_right_aligns_left_edges(page, app_server):
    # tip-right の実物（配当・優待マスタの見出し）。
    page.goto(app_server + "/master")
    help_icon = page.locator(".help.tip-right").first
    help_icon.hover()
    expect(_popover(page)).to_be_visible()
    icon_box = help_icon.bounding_box()
    pop_box = _popover(page).bounding_box()
    assert abs(pop_box["x"] - icon_box["x"]) <= 1
    assert abs(pop_box["y"] - (icon_box["y"] + icon_box["height"] + 8)) <= 1


def test_replaced_element_still_works(page, app_server):
    # 部分更新で差し替わった .help でも委譲で動く。
    page.goto(app_server + "/component-catalog")
    page.evaluate(
        """() => {
          const span = document.createElement('span');
          span.className = 'help';
          span.tabIndex = 0;
          span.dataset.tip = '差し替え後の説明です。';
          span.setAttribute('aria-describedby', 'tooltip-popover');
          span.textContent = '?';
          document.querySelector('main').prepend(span);
        }"""
    )
    page.locator("main > .help").hover()
    expect(_popover(page)).to_be_visible()
    assert _popover(page).inner_text() == "差し替え後の説明です。"
