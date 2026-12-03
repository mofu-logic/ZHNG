"""Issue #229: 描画の回帰 -- ソートをクリアボタンと件数表示の重なり。

購入候補画面で、共通スクリプト（#217）が表の .tblwrap の直前に
挿入する「ソートをクリア」ボタンが、その上にある
「登録件数：N件」の pill（.fcount）と重なって描画される。

固定する振る舞い（契約は tests/test_sort_toolbar_229.py の
docstring が正）:

- 表の直上はツールバー行（クラス .tbltoolbar）として1行に並ぶ。
  クリアボタンはツールバーの中に入り、ツールバーは .tblwrap の
  直前の兄弟要素である。
- 購入候補では、直前にあった .fcount がツールバーの左側に
  収まり（ツールバーの子要素になり、ボタンより左にある）、
  ボタンはツールバーの右端（= 表の右端）にそろう。縦位置は
  中央揃え（中心のずれは許容 2px 以内）。
- 座標で固定する: クリアボタンの boundingBox は .fcount と
  交差しない。
- 他のソート可能な表の画面（保有株一覧・取引履歴・
  配当優待マスタ・優待メモ）でも、クリアボタンがツールバーの
  中にあり右端にそろい、直上の既存要素（保有株一覧の
  フィルタ .filters と追加ボタンの行、売買履歴の追加ボタン、
  配当優待マスタと優待メモの見出し）と交差しない。

赤の確認（変更前）: 購入候補ではボタンの箱（y 201-234）が
.fcount の箱（y 173-206）と実際に交差し（実測、2026-12-04）、
他画面でもツールバーが存在せずボタンは左端に置かれるため、
本ファイルのテストはすべて「ツールバーがまだ無い／重なりが
実在する／右端にそろっていない」という期待した理由で失敗する。
"""

TOLERANCE_PX = 2


def _box(el):
    if el is None:
        return None
    b = el["box"]
    if not b or b["width"] == 0 or b["height"] == 0:
        return None
    b = dict(b)
    b["right"] = b["x"] + b["width"]
    b["bottom"] = b["y"] + b["height"]
    b["cx"] = b["x"] + b["width"] / 2
    b["cy"] = b["y"] + b["height"] / 2
    return b


def _clear_info(page, table_id):
    """表 id にひもづくクリアボタンの情報を返す。

    ボタンは .tblwrap の直前にある要素（ツールバー、または変更前
    の形ではボタン自身）の中から「ソートをクリア」の文言で探す。
    """
    info = page.evaluate(
        """(id) => {
          const table = document.getElementById(id);
          if (!table) return null;
          const anchor = table.closest('.tblwrap') || table;
          const prev = anchor.previousElementSibling;
          const rect = el => {
            const b = el.getBoundingClientRect();
            return {x: b.x, y: b.y, width: b.width, height: b.height};
          };
          let btn = null;
          if (prev) {
            if (prev.tagName === 'BUTTON'
                && prev.textContent.trim() === 'ソートをクリア') {
              btn = prev;
            } else {
              btn = [...prev.querySelectorAll('button')].find(
                b => b.textContent.trim() === 'ソートをクリア') || null;
            }
          }
          return {
            anchor: {box: rect(anchor)},
            prev: prev ? {
              box: rect(prev),
              isToolbar: prev.classList.contains('tbltoolbar'),
              classes: prev.className,
            } : null,
            button: btn ? {box: rect(btn)} : null,
          };
        }""",
        table_id,
    )
    if info is None:
        return None
    return {
        "anchor": _box(info["anchor"]),
        "prev": _box(info["prev"]) if info["prev"] else None,
        "prev_is_toolbar": bool(info["prev"] and info["prev"]["isToolbar"]),
        "button": _box(info["button"]) if info["button"] else None,
    }


def _box_of(page, selector):
    raw = page.locator(selector).first.evaluate(
        """el => {
          const b = el.getBoundingClientRect();
          return {x: b.x, y: b.y, width: b.width, height: b.height};
        }"""
    )
    return _box({"box": raw})


def _intersects(a, b):
    return (
        a["x"] < b["right"] and b["x"] < a["right"]
        and a["y"] < b["bottom"] and b["y"] < a["bottom"]
    )


def _assert_toolbar_at_right(page, table_id):
    info = _clear_info(page, table_id)
    assert info is not None, f"#{table_id} の表が見つからない"
    assert info["prev_is_toolbar"], (
        f"#{table_id} の .tblwrap の直前がツールバー (.tbltoolbar) "
        f"ではない: {info}"
    )
    assert info["button"] is not None, (
        f"#{table_id} のツールバーの中に「ソートをクリア」ボタンが無い"
    )
    # ボタンはツールバー（= 表）の右端にそろう。
    assert abs(info["button"]["right"] - info["anchor"]["right"]) <= (
        TOLERANCE_PX
    ), (
        f"#{table_id} のクリアボタン右端 {info['button']['right']} が"
        f" 表の右端 {info['anchor']['right']} にそろっていない"
    )
    return info


def _assert_no_overlap(page, table_id, other_selector, other_label):
    info = _assert_toolbar_at_right(page, table_id)
    other = _box_of(page, other_selector)
    assert other is not None, f"{other_label} ({other_selector}) が無い"
    assert not _intersects(info["button"], other), (
        f"#{table_id} のクリアボタン {info['button']} が"
        f" {other_label} {other} と交差している"
    )
    return info


# ---------------------------------------------------------- 購入候補


def test_candidates_clear_button_does_not_overlap_fcount(page, app_server):
    """購入候補: クリアボタンと .fcount の箱が交差しない（座標）。"""
    page.goto(app_server + "/candidates")
    info = _clear_info(page, "candidates")
    assert info is not None and info["button"] is not None, info
    fcount = _box_of(page, ".fcount")
    assert fcount is not None
    assert not _intersects(info["button"], fcount), (
        f"クリアボタン {info['button']} が登録件数の表示 "
        f"{fcount} と交差している"
    )


def test_candidates_fcount_and_button_share_one_toolbar_row(
    page, app_server
):
    """購入候補: .fcount はツールバーの左、ボタンは右端、縦は中央。"""
    page.goto(app_server + "/candidates")
    info = _assert_toolbar_at_right(page, "candidates")
    inside = page.evaluate(
        """() => {
          const bar = document.querySelector('.tbltoolbar');
          const fc = document.querySelector('.fcount');
          return {
            fcountInToolbar: !!(bar && fc && bar.contains(fc)),
            fcountIsBeforeButton: !!(bar && fc && bar.querySelector('button')
              && (fc.compareDocumentPosition(bar.querySelector('button'))
                  & Node.DOCUMENT_POSITION_FOLLOWING)),
          };
        }"""
    )
    assert inside["fcountInToolbar"], ".fcount がツールバーの中に入っていない"
    assert inside["fcountIsBeforeButton"], ".fcount がボタンより前に無い"
    fcount = _box_of(page, ".fcount")
    # 左側: 件数表示はボタンの左にあり、重ならない。
    assert fcount["right"] <= info["button"]["x"], (fcount, info["button"])
    # 縦位置は中央揃え: 中心のずれは許容範囲内。
    assert abs(fcount["cy"] - info["button"]["cy"]) <= TOLERANCE_PX, (
        f".fcount の中心 {fcount['cy']} とボタンの中心 "
        f"{info['button']['cy']} がそろっていない（中央揃えでない）"
    )


# ---------------------------------------------------------- 他の画面


def test_holdings_clear_button_does_not_overlap_filters_or_add_row(
    page, app_server
):
    """保有株一覧: フィルタ欄と追加ボタンの行と交差しない。"""
    page.goto(app_server + "/")
    _assert_no_overlap(page, "holdings", ".filters", "フィルタ欄")
    _assert_no_overlap(
        page, "holdings", "#holding-add-open", "保有株の追加ボタン"
    )


def test_history_clear_button_does_not_overlap_add_button(page, app_server):
    """売買履歴（購入）: 「購入を追加」ボタンと交差しない。"""
    page.goto(app_server + "/history")
    _assert_no_overlap(page, "buys", "#buy-add-open", "購入を追加ボタン")


def test_master_clear_button_does_not_overlap_heading(page, app_server):
    """配当・優待マスタ: 見出しと交差しない。"""
    page.goto(app_server + "/master")
    _assert_no_overlap(page, "master", "h2", "見出し")


def test_benefit_memos_clear_button_does_not_overlap_heading(
    page, app_server
):
    """優待メモ: 見出しと交差しない。"""
    page.goto(app_server + "/benefit-memos")
    _assert_no_overlap(page, "benefit-memos", "h2", "見出し")
