"""表内の省略テキスト用ツールチップの Popover API 移行（#708）の実ブラウザ確認。

共有 popover（#tooltip-popover）が .memo-tip のホバー／フォーカスで
全文を出し（300px 幅・トリガーの下6px・左端揃え、画面端では調整し
下に入らなければ上へ）、離れる／blur／Esc で閉じること、「？」側
（270px）との幅の切り替え、動的に生成された要素でも委譲で動くことを
固定する。
"""
from playwright.sync_api import expect


def _popover(page):
    return page.locator("#tooltip-popover")


def _is_open(page):
    return _popover(page).evaluate("el => el.matches(':popover-open')")


def test_hover_shows_full_text_and_leaving_hides(page, app_server):
    page.goto(app_server + "/component-catalog")
    memo = page.locator(".memo-tip").first
    tip = memo.get_attribute("data-tip")
    assert tip and len(tip) > 20
    assert not _is_open(page)
    memo.scroll_into_view_if_needed()
    memo.hover()
    expect(_popover(page)).to_be_visible()
    assert _is_open(page)
    assert _popover(page).inner_text() == tip
    # 配置: トリガーの下6px、左端揃え（右端では画面内に収める）、
    # 幅300px（現行の見た目）。
    trig = memo.bounding_box()
    pop = _popover(page).bounding_box()
    viewport_w = page.evaluate("() => window.innerWidth")
    assert abs(pop["width"] - 300) <= 1
    assert abs(pop["y"] - (trig["y"] + trig["height"] + 6)) <= 1
    expected_x = max(8, min(trig["x"], viewport_w - pop["width"] - 8))
    assert abs(pop["x"] - expected_x) <= 1
    page.mouse.move(0, 0)
    expect(_popover(page)).to_be_hidden()
    assert not _is_open(page)


def test_focus_shows_esc_and_blur_hide(page, app_server):
    page.goto(app_server + "/component-catalog")
    memo = page.locator(".memo-tip").first
    memo.focus()
    expect(_popover(page)).to_be_visible()
    assert _popover(page).inner_text() == memo.get_attribute("data-tip")
    # Esc で閉じ、フォーカスが残っていても再表示しない。
    page.keyboard.press("Escape")
    expect(_popover(page)).to_be_hidden()
    page.wait_for_timeout(200)
    assert not _is_open(page)
    # blur して再フォーカスすればまた出る。
    page.evaluate("() => document.activeElement.blur()")
    memo.focus()
    expect(_popover(page)).to_be_visible()
    page.evaluate("() => document.activeElement.blur()")
    expect(_popover(page)).to_be_hidden()


def test_width_switches_between_memo_and_help(page, app_server):
    # 同じ共有要素で幅だけ切り替える: 表内300px、「？」270px。
    page.goto(app_server + "/component-catalog")
    memo = page.locator(".memo-tip").first
    memo.scroll_into_view_if_needed()
    memo.hover()
    expect(_popover(page)).to_be_visible()
    assert abs(_popover(page).bounding_box()["width"] - 300) <= 1
    help_icon = page.locator(".help").first
    help_icon.scroll_into_view_if_needed()
    help_icon.hover()
    expect(_popover(page)).to_be_visible()
    assert _popover(page).inner_text() == help_icon.get_attribute("data-tip")
    assert abs(_popover(page).bounding_box()["width"] - 270) <= 1
    memo.scroll_into_view_if_needed()
    memo.hover()
    expect(_popover(page)).to_be_visible()
    assert _popover(page).inner_text() == memo.get_attribute("data-tip")
    assert abs(_popover(page).bounding_box()["width"] - 300) <= 1


def test_bottom_right_trigger_flips_above_and_clamps(page, app_server):
    # 下に入らなければ上へ、右端では画面内に収める。
    page.goto(app_server + "/component-catalog")
    page.evaluate(
        """() => {
          const span = document.createElement('span');
          span.className = 'memo-tip';
          span.id = 'memo-tip-corner';
          span.tabIndex = 0;
          span.dataset.tip = '画面の右下にある省略テキストの全文です。'
            + '吹き出しは上に出て、右端は画面内に収まります。';
          span.setAttribute('aria-describedby', 'tooltip-popover');
          span.textContent = '右下の省略テキスト…';
          span.style.position = 'fixed';
          span.style.right = '0';
          span.style.bottom = '0';
          document.body.appendChild(span);
        }"""
    )
    corner = page.locator("#memo-tip-corner")
    corner.hover()
    expect(_popover(page)).to_be_visible()
    trig = corner.bounding_box()
    pop = _popover(page).bounding_box()
    viewport_w = page.evaluate("() => window.innerWidth")
    assert abs(pop["width"] - 300) <= 1
    # 右端は画面内（右余白8px）に収まる。
    assert abs((pop["x"] + pop["width"]) - (viewport_w - 8)) <= 1
    # トリガーの上6pxに出る。
    assert abs((pop["y"] + pop["height"]) - (trig["y"] - 6)) <= 1


def test_dynamically_created_memo_tip_works(page, app_server):
    # 部分更新・動的生成（AIスクリーニングの理由セルと同じ形）でも
    # 委譲で動く。
    page.goto(app_server + "/component-catalog")
    page.evaluate(
        """() => {
          const span = document.createElement('span');
          span.className = 'memo-tip';
          span.tabIndex = 0;
          span.dataset.tip = '動的に生成された省略テキストの全文です。';
          span.setAttribute('aria-describedby', 'tooltip-popover');
          span.textContent = '動的に生成された省略…';
          document.querySelector('main').prepend(span);
        }"""
    )
    dynamic = page.locator("main > .memo-tip")
    dynamic.hover()
    expect(_popover(page)).to_be_visible()
    assert _popover(page).inner_text() == "動的に生成された省略テキストの全文です。"
    page.mouse.move(0, 0)
    expect(_popover(page)).to_be_hidden()
    dynamic.focus()
    expect(_popover(page)).to_be_visible()
