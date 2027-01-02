"""Issue #1028: 銘柄一覧ツールバーの操作ボタンを右端にまとめる。

利用者原文:「銘柄一覧の表のソートをクリア、列の表示とCSV
エクスポートの間の空白はちょっと見栄えが良くないね。右端に
全部寄せよう。並びは、ソートをクリア、CSVエクスポート、
列の表示 かな」

期待する振る舞い（保有／優待／購入候補／すべての各モード）:

- 件数表示（.fcount）はツールバー行の左端にある。
- 操作ボタンは右端にまとまり、左から「ソートをクリア」
  「CSVエクスポート」「列の表示」の順に、同じ行に並ぶ。
  並びは見た目（x 座標）だけでなく DOM 順でも同じにする
  （キーボード操作の順序が見た目と食い違わないため）。
- ボタン同士の間隔は通常のツールバー間隔程度（大きな空白が
  無い）。現行の .tbltoolbar の gap は 10px なので、20px を
  超える間隔は「空白が空いている」として失敗にする。
- 「列の表示」のパネルを開いても、ボタンの並び・間隔は
  変わらない（パネルがボタン間に割り込んで押し広げない）。

現行（#1028 修正前）の実態: 静的ツールバーは件数＋CSV
エクスポートで、base.html の共通スクリプトが件数の直後に
「ソートをクリア」と「列の表示」＋パネルを挿入するため、
DOM は 件数→ソートをクリア→列の表示→パネル→CSV となり、
CSV だけが右端へ離れて「列の表示」との間に大きな空白が
できる。各モードのテストはこの順序と空白で失敗する（赤）。

シード（tests_e2e/conftest.py）: 保有3件（1111 優待あり／
2222／3333）。購入候補・すべてモードでも行が出るよう、
1111 と 4444 を候補に足す。
"""
import psycopg
import pytest
from playwright.sync_api import expect

TOLERANCE_PX = 2
# ボタン同士の間隔の上限。通常のツールバー間隔（gap 10px）の
# 倍までを許し、それを超える空白を「離れている」とみなす。
MAX_BUTTON_GAP_PX = 20

MODES = [
    ("保有", "/stocks/holdings"),
    ("優待", "/stocks/benefits"),
    ("購入候補", "/stocks/candidates"),
    ("すべて", "/stocks/all"),
]

BUTTON_LABELS = ["ソートをクリア", "CSVエクスポート", "列の表示"]

_MEASURE_JS = """() => {
  const rect = el => {
    const b = el.getBoundingClientRect();
    return {x: b.x, y: b.y, width: b.width, height: b.height,
            right: b.right, bottom: b.bottom};
  };
  const table = document.querySelector('table[data-stock-list]');
  if (!table) return {error: '銘柄一覧の表がありません'};
  const anchor = table.closest('.tblwrap') || table;
  const toolbar = anchor.previousElementSibling;
  if (!toolbar || !toolbar.classList.contains('tbltoolbar')) {
    return {error: '表の直前が .tbltoolbar ではありません'};
  }
  // DOM 順はツールバー内の全要素を通した出現順で測る
  // （ボタン群を包む要素があっても順序を判定できるように）。
  const all = [...toolbar.querySelectorAll('*')];
  const items = [];
  const count = toolbar.querySelector('.fcount');
  if (count) {
    items.push({label: '件数表示', domIndex: all.indexOf(count),
                box: rect(count)});
  }
  for (const btn of toolbar.querySelectorAll('button')) {
    const label = (btn.textContent || '').trim();
    if (!['ソートをクリア', 'CSVエクスポート', '列の表示']
        .includes(label)) continue;
    items.push({label: label, domIndex: all.indexOf(btn),
                box: rect(btn)});
  }
  const panel = toolbar.querySelector('[data-column-toggle-panel]');
  return {
    toolbar: rect(toolbar),
    items: items,
    panelVisible: !!panel && panel.getBoundingClientRect().height > 0
      && getComputedStyle(panel).display !== 'none',
  };
}"""


def _seed_candidates(db_url):
    with psycopg.connect(db_url) as conn:
        conn.execute(
            "INSERT INTO candidates(code) VALUES ('1111'), ('4444')"
            " ON CONFLICT(code) DO NOTHING"
        )
        conn.commit()


def _measure(page, app_server, path):
    page.goto(app_server + path)
    page.wait_for_load_state("load")
    # 共通スクリプトが「列の表示」ボタンを挿入し終えるまで待つ。
    expect(page.get_by_role(
        "button", name="列の表示", exact=True).first).to_be_visible()
    return page.evaluate(_MEASURE_JS)


def _problems(measured, mode_label):
    """仕様との差分をすべて集める（最初の1件で止めない）。"""
    problems = []
    prefix = f"[{mode_label}]"
    if "error" in measured:
        return [f"{prefix} {measured['error']}"]
    by_label = {it["label"]: it for it in measured["items"]}
    for label in ["件数表示"] + BUTTON_LABELS:
        if label not in by_label:
            problems.append(
                f"{prefix} ツールバー内に {label!r} がありません: "
                f"{[it['label'] for it in measured['items']]}"
            )
    if problems:
        return problems

    count = by_label["件数表示"]
    buttons = [by_label[label] for label in BUTTON_LABELS]
    toolbar = measured["toolbar"]

    # DOM 順: 件数 → ソートをクリア → CSVエクスポート → 列の表示。
    dom_order = [it["label"] for it in sorted(
        measured["items"], key=lambda it: it["domIndex"])]
    expected_dom = ["件数表示"] + BUTTON_LABELS
    if dom_order != expected_dom:
        problems.append(
            f"{prefix} DOM順が {dom_order} で、"
            f"期待する {expected_dom} ではありません"
        )

    # 件数は左端、最後のボタン（列の表示）は右端。
    if abs(count["box"]["x"] - toolbar["x"]) > TOLERANCE_PX:
        problems.append(
            f"{prefix} 件数表示が左端にありません: "
            f"件数 x={count['box']['x']} vs ツールバー x={toolbar['x']}"
        )
    last = buttons[-1]
    if abs(last["box"]["right"] - toolbar["right"]) > TOLERANCE_PX:
        problems.append(
            f"{prefix} 「列の表示」が右端にありません: "
            f"右端 x={last['box']['right']} vs "
            f"ツールバー右端 x={toolbar['right']}"
        )

    # 同じ行・左から右への並び・ボタン間の空白なし。
    centers_y = [count["box"]["y"] + count["box"]["height"] / 2] + [
        b["box"]["y"] + b["box"]["height"] / 2 for b in buttons]
    for label, cy in zip(["件数表示"] + BUTTON_LABELS, centers_y):
        if abs(cy - centers_y[0]) > TOLERANCE_PX:
            problems.append(
                f"{prefix} {label} の中心 y={cy} が件数表示の"
                f"中心 y={centers_y[0]} と同じ行にありません"
            )
    for left, right in zip(buttons, buttons[1:]):
        gap = right["box"]["x"] - left["box"]["right"]
        if gap < -TOLERANCE_PX:
            problems.append(
                f"{prefix} 「{left['label']}」と「{right['label']}」が"
                f"左から右の順に並んでいません（間隔 {gap:.1f}px）"
            )
        elif gap > MAX_BUTTON_GAP_PX:
            problems.append(
                f"{prefix} 「{left['label']}」と「{right['label']}」の"
                f"間に {gap:.1f}px の空白があります"
                f"（上限 {MAX_BUTTON_GAP_PX}px、右端にまとまって"
                "いません）"
            )
    return problems


@pytest.mark.parametrize(
    "mode_label,path", MODES, ids=[label for label, _ in MODES])
def test_stock_list_toolbar_buttons_grouped_at_right_end(
        page, app_server, db_url, mode_label, path):
    """各モードで件数は左端、ボタンは右端に指定順で空白なく並ぶ。"""
    _seed_candidates(db_url)
    measured = _measure(page, app_server, path)
    problems = _problems(measured, mode_label)
    assert not problems, "\n".join(problems)


def test_column_panel_open_keeps_toolbar_layout(
        page, app_server, db_url):
    """「列の表示」パネルを開いてもボタンの並び・間隔は変わらない。"""
    _seed_candidates(db_url)
    _measure(page, app_server, "/stocks/holdings")
    page.get_by_role(
        "button", name="列の表示", exact=True).first.click()
    expect(page.locator(
        "[data-column-toggle-panel]:visible").first).to_be_visible()
    measured = page.evaluate(_MEASURE_JS)
    assert measured["panelVisible"], "列の表示パネルが開いていません"
    problems = _problems(measured, "保有・パネル表示中")
    assert not problems, "\n".join(problems)
