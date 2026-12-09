"""購入候補画面のツールバー是正（PR #364 の不具合修正）: E2E。

不具合（現状）: /candidates では表のツールバー（.tbltoolbar）が
2つ生成されてしまう。
- テンプレート手書きのもの（件数表示＋CSVエクスポートボタン。
  ボタンは素の button でメインボタンの見た目）
- base.html の共通JS（ソート基盤）が生成したもの
  （「ソートをクリア」だけが入る）

原因は、共通JSが手書きツールバーを取り込む条件
（prev の子要素が .fcount だけのとき）を、子要素が2つある
購入候補では満たさないことにある。

是正後の期待する振る舞い（仕様）:

1. 購入候補画面で、候補表に対する .tbltoolbar は描画後
   （JS実行後）に1つだけ存在する。
2. そのツールバーの左端に件数表示（.fcount）があり、右側に
   表への操作ボタン（「ソートをクリア」と「CSVエクスポート」）が
   同じ行（同じ y 座標）に並ぶ。
3. ボタンの並び順は「件数表示 → ソートをクリア →
   CSVエクスポート」で、CSVエクスポートが右端に置かれる
   （2026-12-09 ろじさん確認。保有銘柄一覧の並び
   「件数→ソートをクリア→列の表示」と同じ考え方で、
   条件付きで現れる「ソートをクリア」を左、常設の操作を
   右端に固定する）。DOM順と x 座標の順序の両方で確認する。
4. CSVエクスポートボタンは他画面のツールバー操作と同じ
   subbtn クラスを持つ（メインボタンの見た目ではない）。
5. CSVエクスポートの機能自体は現行どおり: 現在の絞り込み条件を
   適用した全件が、UTF-8（BOM付き）・CRLF、ファイル名
   candidates-YYYYMMDD.csv（JST当日）でダウンロードできる。
   （この項目は現行でも満たすため回帰防止として固定する。）

シード（tests_e2e/conftest.py）＋本ファイルの追加行:
- 1111: テスト電気（優待あり）、2222: サンプル食品、
  3333: モデル銀行を購入候補に登録する。
"""
from datetime import datetime
from zoneinfo import ZoneInfo

import psycopg
from playwright.sync_api import expect

TOLERANCE_PX = 2

_MEASURE_JS = """() => {
  const rect = el => {
    const b = el.getBoundingClientRect();
    return {x: b.x, y: b.y, width: b.width, height: b.height,
            right: b.right, bottom: b.bottom};
  };
  const describe = el => ({
    label: (el.textContent || '').trim().slice(0, 40),
    tag: el.tagName,
    classes: typeof el.className === 'string' ? el.className : '',
    box: rect(el),
  });
  const table = document.querySelector('#candidates');
  const anchor = table ? (table.closest('.tblwrap') || table) : null;
  const toolbars = [...document.querySelectorAll('.tbltoolbar')]
    .map(tb => ({box: rect(tb), children: [...tb.children].map(describe)}));
  return {
    toolbarCount: toolbars.length,
    toolbars: toolbars,
    anchorPrevIsToolbar: !!(
      anchor && anchor.previousElementSibling
      && anchor.previousElementSibling.classList.contains('tbltoolbar')),
  };
}"""


def _add_candidates(db_url):
    with psycopg.connect(db_url) as conn:
        conn.execute(
            "INSERT INTO candidates(code) VALUES"
            " ('1111'), ('2222'), ('3333')"
            " ON CONFLICT(code) DO NOTHING"
        )
        conn.commit()


def _measure(page, app_server):
    page.goto(app_server + "/candidates")
    page.wait_for_load_state("load")
    expect(page.locator("#candidates tbody tr")).to_have_count(3)
    return page.evaluate(_MEASURE_JS)


def _single_toolbar(measured):
    assert measured["toolbarCount"] == 1, (
        f".tbltoolbar は1つだけのはずが {measured['toolbarCount']} 個あります: "
        f"{[tb['children'] for tb in measured['toolbars']]}"
    )
    assert measured["anchorPrevIsToolbar"], (
        "候補表（.tblwrap）の直前が .tbltoolbar ではありません"
    )
    return measured["toolbars"][0]


def _child(toolbar, label):
    for child in toolbar["children"]:
        if child["label"] == label:
            return child
    raise AssertionError(
        f"ツールバー内に {label!r} がありません: "
        f"{[c['label'] for c in toolbar['children']]}"
    )


def _find(measured, label):
    """全ツールバーを横断してラベルで要素を探す（toolbar番号付き）。

    是正前は要素が2つのツールバーに分かれているため、個別の仕様
    （同じ行・並び順・クラス）の失敗理由を直接示せるよう、
    単一ツールバーの前提で握り潰さず横断して探す。
    """
    for idx, tb in enumerate(measured["toolbars"]):
        for child in tb["children"]:
            if child["label"] == label or label in child["label"]:
                return idx, child
    raise AssertionError(
        f"{label!r} がどのツールバーにもありません: "
        f"{[[c['label'] for c in tb['children']] for tb in measured['toolbars']]}"
    )


def test_candidates_has_single_toolbar_after_js(page, app_server, db_url):
    """仕様1: 描画後、候補表の .tbltoolbar は1つだけ存在する。"""
    _add_candidates(db_url)
    measured = _measure(page, app_server)
    toolbar = _single_toolbar(measured)
    labels = [c["label"] for c in toolbar["children"]]
    assert any("データ数" in label for label in labels), labels
    assert "ソートをクリア" in labels, labels
    assert "CSVエクスポート" in labels, labels


def test_toolbar_items_are_on_same_row(page, app_server, db_url):
    """仕様2: 件数表示と両ボタンが同じツールバーの同じ行に並ぶ。"""
    _add_candidates(db_url)
    measured = _measure(page, app_server)
    fcount_i, fcount = _find(measured, "データ数")
    clear_i, clear = _find(measured, "ソートをクリア")
    export_i, export = _find(measured, "CSVエクスポート")
    assert "fcount" in fcount["classes"], fcount
    items = [("件数表示", fcount), ("ソートをクリア", clear),
             ("CSVエクスポート", export)]
    centers_y = [it["box"]["y"] + it["box"]["height"] / 2
                 for _, it in items]
    for (label, _), cy in zip(items, centers_y):
        assert abs(cy - centers_y[0]) <= TOLERANCE_PX, (
            f"{label} の中心 y={cy} が件数表示の中心 y={centers_y[0]} "
            f"と同じ行にありません（許容誤差 {TOLERANCE_PX}px）。"
            f"y座標: {[it['box']['y'] for _, it in items]}"
        )
    assert fcount_i == clear_i == export_i, (
        f"3要素が同じツールバーに収まっていません"
        f"（toolbar番号: 件数={fcount_i} クリア={clear_i} "
        f"CSV={export_i}、ツールバー総数={measured['toolbarCount']}）"
    )
    toolbar = measured["toolbars"][fcount_i]
    assert fcount["box"]["x"] == min(it["box"]["x"] for _, it in items), items
    assert abs(fcount["box"]["x"] - toolbar["box"]["x"]) <= TOLERANCE_PX, (
        f"件数表示がツールバーの左端にありません: {fcount['box']} "
        f"vs toolbar {toolbar['box']}"
    )


def test_toolbar_button_order_clear_then_export_at_right_end(
        page, app_server, db_url):
    """仕様3: 並び順は 件数 → ソートをクリア → CSVエクスポート（右端）。"""
    _add_candidates(db_url)
    measured = _measure(page, app_server)
    # 文書全体でのDOM順（是正前は手書き分とJS生成分に分かれる）。
    flat = [c for tb in measured["toolbars"] for c in tb["children"]]
    labels = [c["label"] for c in flat]
    _, fcount = _find(measured, "データ数")
    _, clear = _find(measured, "ソートをクリア")
    _, export = _find(measured, "CSVエクスポート")
    assert "データ数" in labels[0], labels
    assert labels.index("ソートをクリア") < labels.index("CSVエクスポート"), (
        f"DOM順が「ソートをクリア → CSVエクスポート」ではありません: {labels}"
    )
    assert fcount["box"]["x"] < clear["box"]["x"] < export["box"]["x"], (
        f"x座標の順序が 件数({fcount['box']['x']}) < "
        f"ソートをクリア({clear['box']['x']}) < "
        f"CSVエクスポート({export['box']['x']}) ではありません"
    )
    rightmost = max(c["box"]["right"] for c in flat)
    assert export["box"]["right"] == rightmost, (
        f"CSVエクスポートが右端ではありません: {export['box']} "
        f"vs 右端 {rightmost}"
    )
    # 右端＝単一ツールバーの最後の要素であること。
    toolbar = _single_toolbar(measured)
    assert toolbar["children"][-1]["label"] == "CSVエクスポート", (
        f"CSVエクスポートがツールバーの最後の要素ではありません: "
        f"{[c['label'] for c in toolbar['children']]}"
    )


def test_csv_export_button_uses_subbtn(page, app_server, db_url):
    """仕様4: CSVエクスポートボタンは subbtn クラスを持つ。"""
    _add_candidates(db_url)
    measured = _measure(page, app_server)
    _, export = _find(measured, "CSVエクスポート")
    assert export["tag"] == "BUTTON", export
    assert "subbtn" in export["classes"].split(), (
        f"CSVエクスポートボタンのクラスは {export['classes']!r} で、"
        "他画面のツールバー操作と同じ subbtn が付いていません"
    )


def test_csv_export_download_keeps_current_behavior(
        page, app_server, db_url):
    """仕様5（回帰防止）: 絞り込み適用・BOM付きUTF-8・CRLF・JST当日の名前。"""
    _add_candidates(db_url)
    page.goto(app_server + "/candidates")
    page.wait_for_load_state("load")
    expect(page.locator("#candidates tbody tr")).to_have_count(3)

    # 優待ありのみに絞り込む（シードでは 1111 のみ優待あり）。
    page.check("#cf-benefit")
    expect(page.locator("#candidates tbody tr")).to_have_count(1)
    expect(page.locator("#candidates tbody td.code")).to_contain_text("1111")

    with page.expect_download() as download_info:
        page.get_by_role("button", name="CSVエクスポート",
                         exact=True).click()
    download = download_info.value
    expected_name = "candidates-{}.csv".format(
        datetime.now(ZoneInfo("Asia/Tokyo")).strftime("%Y%m%d"))
    assert download.suggested_filename == expected_name, (
        f"ファイル名: 期待={expected_name} 実際={download.suggested_filename}"
    )
    import pathlib
    content = pathlib.Path(download.path()).read_bytes()
    assert content.startswith(b"\xef\xbb\xbf"), "BOM が付いていません"
    body = content[len(b"\xef\xbb\xbf"):]
    assert b"\r\n" in body, "CRLF が含まれていません"
    stripped = body.replace(b"\r\n", b"")
    assert b"\n" not in stripped and b"\r" not in stripped, (
        "CRLF 以外の改行が含まれています"
    )
    text = content.decode("utf-8-sig")
    assert "1111" in text, text
    assert "2222" not in text and "3333" not in text, (
        f"絞り込み条件が適用されていません: {text}"
    )
