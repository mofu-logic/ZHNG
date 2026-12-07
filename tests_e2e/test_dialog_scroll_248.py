"""Issue #248: 長いダイアログとメモ入力欄の e2e テスト。

仕様（正本は DESIGN.md のダイアログの型とメモ入力欄の型）:
- ダイアログは画面の高さを超えない（高さに上限）。中身が超える
  場合はタイトルとボタン行を固定し、中身だけをスクロールさせる。
  確定ボタンには常時届くこと。
- スクロールバーは表示しない。続きがあることは、スクロール領域の
  端（上端・下端）に出る柔らかい影で示す。
- メモ入力欄（テキストエリア）は入力に合わせて自動で伸び、上限を
  超えた分は欄内部のスクロールで受ける。手動リサイズはしない。

スクロールシャドウの契約（テスト2、本ファイルで定義する）:
実装担当は次の契約を満たすこと。観測対象は、ダイアログ (.dlg) の
内側にあるスクロール領域（scrollHeight > clientHeight になり得て、
computed style の overflow-y が auto / scroll の要素）とする。

- スクロール領域は、属性 data-shadow-top と data-shadow-bottom を
  常に持ち、値は "true" / "false" のどちらかとする。
  - data-shadow-top="true" は、上端に影が出ている（＝上に続きが
    ある、scrollTop > 0）ことを示す。先頭では "false"。
  - data-shadow-bottom="true" は、下端に影が出ている（＝下に続き
    がある、末尾までスクロールしていない）ことを示す。末尾では
    "false"。
  - 中間位置では両方 "true" になる。
- 属性の更新はスクロール位置の変化に追随すること（初期表示・
  スクロール直後の両方で上記の値になること）。
- スクロールバー非表示は、スクロール領域の computed style で
  scrollbar-width: none、または ::-webkit-scrollbar の幅 0px の
  どちらかで満たすこと（テストはどちらか一方で合格とする）。

この契約は結果ファイル (dialog-248-results.md) にも転記する。
"""

import psycopg
from playwright.sync_api import expect

VIEWPORT_HEIGHT = 500

EVENT_DIALOG = "#stock-event-add-overlay .dlg"
EVENT_SUBMIT = "#stock-event-form button[type='submit']"
BUY_DIALOG = "#buy-add-overlay .dlg"
BUY_SUBMIT = "#buy-form button[type='submit']"


def _open_event_dialog(page, app_server):
    """短いビューポートで /orders-and-stock-events の株式イベント追加を開く。"""
    page.set_viewport_size(
        {"width": 1280, "height": VIEWPORT_HEIGHT}
    )
    page.goto(app_server + "/orders-and-stock-events")
    page.click('[data-tab="stock-events"]')
    page.click("#stock-event-add-open")
    dlg = page.locator(EVENT_DIALOG)
    expect(dlg).to_be_visible()
    return dlg

def _assert_submit_inside_and_hittable(dlg, submit):
    """確定ボタンがダイアログ内側にあり、中心が実際に当たること。

    ビューポート基準だけでは、ボタン行がダイアログの右側へ
    はみ出した場合（#319 の回帰）を検出できないため、ダイアログ
    矩形との包含と elementFromPoint の両方を見る。
    """
    dbox = dlg.bounding_box()
    sbox = submit.bounding_box()
    assert dbox is not None and sbox is not None
    assert sbox["x"] >= dbox["x"] - 1, (
        f"確定ボタンがダイアログの左端より左: "
        f"btn x={sbox['x']:.0f} dlg x={dbox['x']:.0f}"
    )
    assert sbox["x"] + sbox["width"] <= dbox["x"] + dbox["width"] + 1, (
        f"確定ボタンがダイアログの右端より右にはみ出しています: "
        f"btn right={sbox['x'] + sbox['width']:.0f} "
        f"dlg right={dbox['x'] + dbox['width']:.0f}"
    )
    assert sbox["y"] >= dbox["y"] - 1
    assert sbox["y"] + sbox["height"] <= dbox["y"] + dbox["height"] + 1, (
        "確定ボタンがダイアログの下端より下にはみ出しています"
    )
    hittable = submit.evaluate(
        """(el) => {
          const r = el.getBoundingClientRect();
          const hit = document.elementFromPoint(
            r.left + r.width / 2, r.top + r.height / 2);
          return hit === el || el.contains(hit);
        }"""
    )
    assert hittable, (
        "確定ボタンの中心への elementFromPoint がボタン自身"
        "（またはその子孫）ではありません"
    )


def _open_buy_dialog(page, app_server):
    page.set_viewport_size(
        {"width": 1280, "height": VIEWPORT_HEIGHT}
    )
    page.goto(app_server + "/orders-and-stock-events")
    page.click("#buy-add-open")
    dlg = page.locator(BUY_DIALOG)
    expect(dlg).to_be_visible()
    return dlg


def _scroll_region_state(dlg):
    """ダイアログ内のスクロール領域の状態を dict で返す。

    スクロール領域が無ければ None。位置情報（タイトル／ボタン行）
    も同時に返す。
    """
    return dlg.evaluate(
        """(dlg) => {
          const region = [...dlg.querySelectorAll('*')].find(el => {
            const oy = getComputedStyle(el).overflowY;
            return (oy === 'auto' || oy === 'scroll')
              && el.scrollHeight > el.clientHeight + 1;
          });
          const title = dlg.querySelector('.dlg-title');
          const btns = dlg.querySelector('.dlg-btns');
          const rect = (el) => el ? {
            top: el.getBoundingClientRect().top,
            bottom: el.getBoundingClientRect().bottom,
            height: el.getBoundingClientRect().height,
          } : null;
          if (!region) {
            return {region: null, title: rect(title),
                    btns: rect(btns)};
          }
          return {
            region: {
              scrollTop: region.scrollTop,
              scrollHeight: region.scrollHeight,
              clientHeight: region.clientHeight,
              shadowTop: region.getAttribute('data-shadow-top'),
              shadowBottom: region.getAttribute(
                'data-shadow-bottom'),
              scrollbarWidth: getComputedStyle(region)
                .scrollbarWidth,
              webkitScrollbarWidth: getComputedStyle(
                region, '::-webkit-scrollbar').width,
            },
            title: rect(title),
            btns: rect(btns),
          };
        }"""
    )


def _scroll_region_to(dlg, where):
    """スクロール領域を top / middle / bottom へ動かす。"""
    dlg.evaluate(
        """(dlg, where) => {
          const region = [...dlg.querySelectorAll('*')].find(el => {
            const oy = getComputedStyle(el).overflowY;
            return (oy === 'auto' || oy === 'scroll')
              && el.scrollHeight > el.clientHeight + 1;
          });
          if (!region) return false;
          if (where === 'bottom') {
            region.scrollTop = region.scrollHeight;
          } else if (where === 'middle') {
            region.scrollTop =
              (region.scrollHeight - region.clientHeight) / 2;
          } else {
            region.scrollTop = 0;
          }
          region.dispatchEvent(new Event('scroll'));
          return true;
        }""",
        where,
    )
    # 属性・スタイルの追随は非同期でもよいが、描画1フレーム分待つ
    dlg.page.wait_for_timeout(200)


def test_tall_dialog_fits_viewport_and_submit_reachable(
    page, app_server
):
    """背の高いダイアログ: 高さ上限・確定ボタン到達・固定行。"""
    dlg = _open_event_dialog(page, app_server)

    box = dlg.bounding_box()
    assert box is not None
    # (a) ダイアログがビューポートの高さを超えない
    assert box["height"] <= VIEWPORT_HEIGHT + 1, (
        f"ダイアログの高さ {box['height']:.0f}px がビューポート"
        f" {VIEWPORT_HEIGHT}px を超えています"
    )
    assert box["y"] >= -1
    assert box["y"] + box["height"] <= VIEWPORT_HEIGHT + 1

    # (b) 確定ボタンがビューポート内に表示され、通常のクリックで
    # 押せる（空フォームなので検証で送信は止まるが、クリック自体が
    # 届くことがここでの確認対象）
    submit = page.locator(EVENT_SUBMIT)
    sbox = submit.bounding_box()
    assert sbox is not None
    assert sbox["y"] >= 0, "確定ボタンがビューポートの上端より上"
    assert sbox["y"] + sbox["height"] <= VIEWPORT_HEIGHT + 1, (
        "確定ボタンがビューポートの下端より下にあります: "
        f"bottom={sbox['y'] + sbox['height']:.0f}px"
    )
    _assert_submit_inside_and_hittable(dlg, submit)
    # 是正・第2弾で仕様変更: 確定ボタンは銘柄コードが引けるまで
    # 無効なため、引けるコードを入れて有効化してからクリックする
    # （他の必須欄は空のままなので検証で送信は止まる）。
    page.locator(
        "#stock-event-form input[name='code']").fill("1111")
    expect(submit).to_be_enabled()
    submit.click()
    expect(dlg).to_be_visible()

    # (c) 中身をスクロールしてもタイトルとボタン行が動かない
    before = _scroll_region_state(dlg)
    assert before["region"] is not None, (
        "ダイアログ内にスクロール領域（overflow-y: auto/scroll で"
        "内容があふれる要素）がありません"
    )
    _scroll_region_to(dlg, "bottom")
    after = _scroll_region_state(dlg)
    assert after["region"]["scrollTop"] > 0, (
        "スクロール領域を末尾方向へ動かせませんでした"
    )
    assert abs(after["title"]["top"] - before["title"]["top"]) <= 1
    assert abs(after["btns"]["top"] - before["btns"]["top"]) <= 1



def test_buy_dialog_submit_inside_and_hittable(page, app_server):
    """購入の追加ダイアログでも確定ボタンが内側で当たること。"""
    dlg = _open_buy_dialog(page, app_server)
    box = dlg.bounding_box()
    assert box is not None
    assert box["height"] <= VIEWPORT_HEIGHT + 1
    submit = page.locator(BUY_SUBMIT)
    _assert_submit_inside_and_hittable(dlg, submit)


def test_scroll_shadow_follows_scroll_position(page, app_server):
    """スクロールシャドウ: 位置に応じて端の影の出方が変わる。

    契約はモジュール冒頭の docstring のとおり（data-shadow-top /
    data-shadow-bottom 属性で観測する）。
    """
    dlg = _open_event_dialog(page, app_server)

    state = _scroll_region_state(dlg)
    assert state["region"] is not None, (
        "ダイアログ内にスクロール領域がありません"
    )
    region = state["region"]
    # スクロールバーは表示しない（契約のどちらかの形で満たす）
    assert (
        region["scrollbarWidth"] == "none"
        or region["webkitScrollbarWidth"] == "0px"
    ), (
        "スクロール領域のスクロールバーが非表示になっていません: "
        f"scrollbar-width={region['scrollbarWidth']}, "
        f"::-webkit-scrollbar width={region['webkitScrollbarWidth']}"
    )
    # 先頭: 上端の影なし、下端の影あり
    assert region["shadowTop"] == "false", (
        f"先頭では data-shadow-top は false のはず: "
        f"実際={region['shadowTop']}"
    )
    assert region["shadowBottom"] == "true", (
        f"先頭では data-shadow-bottom は true のはず: "
        f"実際={region['shadowBottom']}"
    )

    # 中間: 両端に影
    _scroll_region_to(dlg, "middle")
    region = _scroll_region_state(dlg)["region"]
    assert region["scrollTop"] > 0
    assert region["shadowTop"] == "true", (
        f"中間では data-shadow-top は true のはず: "
        f"実際={region['shadowTop']}"
    )
    assert region["shadowBottom"] == "true", (
        f"中間では data-shadow-bottom は true のはず: "
        f"実際={region['shadowBottom']}"
    )

    # 末尾: 上端の影あり、下端の影なし
    _scroll_region_to(dlg, "bottom")
    region = _scroll_region_state(dlg)["region"]
    assert region["shadowTop"] == "true", (
        f"末尾では data-shadow-top は true のはず: "
        f"実際={region['shadowTop']}"
    )
    assert region["shadowBottom"] == "false", (
        f"末尾では data-shadow-bottom は false のはず: "
        f"実際={region['shadowBottom']}"
    )


def _add_candidate(db_url):
    with psycopg.connect(db_url) as conn:
        conn.execute(
            "INSERT INTO candidates(code) VALUES ('1111')"
            " ON CONFLICT(code) DO NOTHING"
        )
        conn.commit()


def _memo_textarea(page, app_server, db_url):
    """購入候補の編集ダイアログを開いてメモ欄を返す。"""
    _add_candidate(db_url)
    page.goto(app_server + "/candidates")
    row = page.locator("#candidates tbody tr").filter(has_text="1111")
    row.locator("button[data-edit-candidate]").click()
    dlg = page.locator("body > .dlg-overlay .dlg").last
    expect(dlg.locator(".dlg-title")).to_contain_text("1111")
    area = dlg.locator("textarea")
    expect(area).to_be_visible()
    return area


def _area_metrics(area):
    return area.evaluate(
        """(el) => ({
          height: el.getBoundingClientRect().height,
          scrollHeight: el.scrollHeight,
          clientHeight: el.clientHeight,
          scrollTop: el.scrollTop,
          overflowY: getComputedStyle(el).overflowY,
          resize: getComputedStyle(el).resize,
        })"""
    )


def test_memo_textarea_autogrows_caps_and_no_manual_resize(
    page, app_server, db_url
):
    """メモ入力欄: 自動で伸び、上限で止まり、内部スクロール。"""
    area = _memo_textarea(page, app_server, db_url)

    # (c) 手動リサイズはしない
    initial = _area_metrics(area)
    assert initial["resize"] == "none", (
        f"メモ入力欄の resize は none のはず: "
        f"実際={initial['resize']}"
    )

    # (a) 複数行入力すると高さが伸びる
    area.fill("\n".join(f"メモ{i}行目" for i in range(1, 9)))
    grown = _area_metrics(area)
    assert grown["height"] > initial["height"] + 10, (
        f"入力してもメモ入力欄が伸びません: "
        f"{initial['height']:.0f}px -> {grown['height']:.0f}px"
    )

    # (b) 上限で伸びが止まり、それ以上は欄内部でスクロールできる
    area.fill("\n".join(f"メモ{i}行目" for i in range(1, 41)))
    capped = _area_metrics(area)
    area.fill("\n".join(f"メモ{i}行目" for i in range(1, 81)))
    beyond = _area_metrics(area)
    assert abs(beyond["height"] - capped["height"]) <= 2, (
        f"上限を超えてもメモ入力欄が伸び続けています: "
        f"40行={capped['height']:.0f}px 80行={beyond['height']:.0f}px"
    )
    assert beyond["scrollHeight"] > beyond["clientHeight"], (
        "上限超過分が欄内部でスクロールできる状態になっていません"
        f" (scrollHeight={beyond['scrollHeight']}, "
        f"clientHeight={beyond['clientHeight']})"
    )
    assert beyond["overflowY"] in ("auto", "scroll"), (
        f"メモ入力欄の overflow-y は auto/scroll のはず: "
        f"実際={beyond['overflowY']}"
    )
    scrolled = area.evaluate(
        "(el) => { el.scrollTop = el.scrollHeight;"
        " return el.scrollTop; }"
    )
    assert scrolled > 0, "メモ入力欄の内部をスクロールできません"
