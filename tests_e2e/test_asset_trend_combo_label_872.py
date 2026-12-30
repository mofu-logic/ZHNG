"""Issue #872: 資産推移グラフの組み合わせまわりの見え方。

#893 で属性行（属性ごとに1行）へ変わったため、1280px で
組み合わせ行がラベル横並び・短い固定幅で収まること、同じ
属性行の入力欄の位置がそろうこと、「資産推移」見出しが
グラフ枠の上にあること、切り替え・名前変更・前提変更が
操作できることを実ブラウザで確認する。
"""
from playwright.sync_api import expect

MEASURE = """
() => {
  const cs = (sel) => {
    const el = document.querySelector(sel);
    const s = getComputedStyle(el);
    const r = el.getBoundingClientRect();
    return {
      fontSize: s.fontSize, fontWeight: s.fontWeight,
      paddingTop: s.paddingTop, paddingLeft: s.paddingLeft,
      top: r.top, bottom: r.bottom, left: r.left, right: r.right,
      height: r.height,
    };
  };
  const heading = [...document.querySelectorAll('h2')]
    .find((el) => el.textContent.trim() === '資産推移');
  const wrap = document.querySelector('.trend-chart-wrap');
  const visible = document.querySelector('.trend-visible-label');
  return {
    comboLabel: cs('label[for="combo-switch"]'),
    comboSelect: cs('#combo-switch'),
    nameLabel: cs('label[for="combo-name"]'),
    nameInput: cs('#combo-name'),
    addButton: cs('#add-combo'),
    deleteButton: cs('#delete-combo'),
    toolbar: cs('.attr-row'),
    selectLabel: cs('label[for="edit-asset"]'),
    selectInput: cs('#edit-asset'),
    assumpLabel: cs('label[for="edit-contrib-age"]'),
    assumpInput: cs('#edit-contrib-age'),
    hint: cs('.attr-fields .help'),
    unit: cs('.lg-unit span'),
    row1Tops: ['#edit-start-age', '#edit-yield-main']
      .map((sel) => cs(sel).top),
    row2Tops: ['#edit-inflation-living-housing', '#edit-inflation-tax']
      .map((sel) => cs(sel).top),
    heading: heading ? {
      fontSize: getComputedStyle(heading).fontSize,
      bottom: heading.getBoundingClientRect().bottom,
    } : null,
    wrapTop: wrap.getBoundingClientRect().top,
    visibleInsideWrap: wrap.contains(visible),
  };
}
"""


def test_combo_toolbar_large_inputs_at_1280(page, app_server):
    page.set_viewport_size({"width": 1280, "height": 900})
    page.goto(app_server + "/asset-trend-graph")
    switch = page.locator("#combo-switch")
    expect(switch.locator("option")).to_have_count(2)

    m = page.evaluate(MEASURE)

    # ラベル横並び（14px太字）＋リスト・名前欄16px・余白6px 8px。
    for label, control in ((m["comboLabel"], m["comboSelect"]),
                           (m["nameLabel"], m["nameInput"])):
        assert label["fontSize"] == "14px"
        assert label["fontWeight"] == "700"
        assert label["right"] <= control["left"]
        assert label["top"] < control["bottom"]
        assert control["top"] < label["bottom"]
        assert control["fontSize"] == "16px"
        assert control["paddingTop"] == "6px"
        assert control["paddingLeft"] == "8px"

    # 組み合わせ行は属性行で、ボタンは現行14.5pxのまま。
    # 1280pxではボタンが2行目へ折り返し、項目列の左端から
    # 左寄せになる（#893）。
    assert m["addButton"]["fontSize"] == "14.5px"
    assert m["toolbar"]["height"] < 140
    if m["addButton"]["top"] > m["comboSelect"]["bottom"]:
        assert abs(m["addButton"]["left"]
                   - m["comboLabel"]["left"]) < 2

    # 選択欄・前提入力欄もラベル14px・入力16px、「？」・単位14px。
    assert m["selectLabel"]["fontSize"] == "14px"
    assert m["selectInput"]["fontSize"] == "16px"
    assert m["selectInput"]["paddingTop"] == "6px"
    assert m["assumpLabel"]["fontSize"] == "14px"
    assert m["assumpInput"]["fontSize"] == "16px"
    assert m["assumpInput"]["paddingTop"] == "6px"
    assert m["hint"]["fontSize"] == "14px"
    assert m["unit"]["fontSize"] == "14px"

    # 同じ属性行の入力欄の上端がそろう（ラベル横並び）。
    for tops in (m["row1Tops"], m["row2Tops"]):
        assert max(tops) - min(tops) < 2

    # 「資産推移」見出しはグラフ枠の上（h2・18px）、
    # 「グラフに表示：」は枠の中に残る。
    assert m["heading"] is not None
    assert m["heading"]["fontSize"] == "18px"
    assert m["heading"]["bottom"] <= m["wrapTop"]
    assert m["visibleInsideWrap"]

    # 操作：長い名前でも行が崩れず、下書き→上書き保存で確定する。
    name = page.locator("#combo-name")
    name.fill("あ" * 30)
    name.press("Tab")
    expect(page.locator("#combo-dirty")).to_be_visible()
    m2 = page.evaluate(MEASURE)
    assert m2["toolbar"]["height"] < 140
    page.get_by_role("button", name="上書き保存").click()
    expect(page.locator("#combo-dirty")).to_be_hidden()
    expect(switch.locator("option").first).to_have_text("あ" * 30)

    switch.select_option(index=1)
    expect(name).to_have_value("組み合わせ2")
    yield_main = page.locator("#edit-yield-main")
    yield_main.fill("5")
    with page.expect_response(
            lambda r: "/api/v1/asset-trend-graph/preview" in r.url
            and r.request.method == "POST"):
        yield_main.blur()
    expect(page.locator("#legend")).to_contain_text("運用利回り 年率5.0%")
    page.get_by_role("button", name="上書き保存").click()
    expect(page.locator("#combo-dirty")).to_be_hidden()
    page.reload()
    expect(page.locator("#combo-switch")).to_have_value(
        page.locator("#combo-switch option").nth(1)
        .get_attribute("value"))
    expect(page.locator("#edit-yield-main")).to_have_value("5")
