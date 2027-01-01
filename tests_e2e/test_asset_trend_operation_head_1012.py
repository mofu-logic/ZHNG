"""Issue #1012: 運用見出しが2行にまたがる描画の回帰テスト。

1280px で、属性見出しは5つ（組み合わせ／使う保存／運用／費用／
年金）だけ並び、空の見出しが無いこと。「運用」見出しの高さが
1行目（利回り）と2行目（配当の上昇率）の両方にまたがり、
配当・分配金の上昇率は1行目より下の行にあることを座標で固定する。
"""
from playwright.sync_api import expect

MEASURE = """
() => {
  const rect = (el) => {
    const r = el.getBoundingClientRect();
    return {top: r.top, bottom: r.bottom, left: r.left,
            width: r.width, height: r.height};
  };
  const heads = [...document.querySelectorAll('.attr-head')];
  const operation = heads.find(
    (el) => el.textContent.trim() === '運用');
  return {
    headTexts: heads.map((el) => el.textContent.trim()),
    operationHead: rect(operation),
    yieldMain: rect(document.querySelector('#edit-yield-main')),
    dividendGrowth: rect(
      document.querySelector('#edit-dividend-growth')),
    distributionGrowth: rect(
      document.querySelector('#edit-distribution-growth')),
    cashReserve: rect(document.querySelector('#edit-cash-reserve')),
  };
}
"""


def test_operation_head_spans_two_lines(page, app_server):
    page.set_viewport_size({"width": 1280, "height": 900})
    page.goto(app_server + "/asset-trend-graph")
    expect(page.locator("#combo-switch option")).to_have_count(2)

    m = page.evaluate(MEASURE)

    # 空の見出しは無く、属性見出しは5つだけ。
    assert m["headTexts"] == [
        "組み合わせ", "使う保存", "運用", "費用", "年金"]
    # 2行目は1行目より下にあり、2項目は同じ行に並ぶ。
    assert m["dividendGrowth"]["top"] > m["yieldMain"]["bottom"]
    assert abs(m["dividendGrowth"]["top"]
               - m["distributionGrowth"]["top"]) < 2
    # 「運用」見出しは1行目の上端から2行目の下端までまたがる。
    head = m["operationHead"]
    assert head["top"] <= m["yieldMain"]["top"] + 2, m
    assert head["bottom"] >= m["dividendGrowth"]["bottom"] - 2, m
    assert head["height"] > m["yieldMain"]["height"] * 1.5, m
