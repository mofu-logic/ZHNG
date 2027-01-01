"""Issue #881: 資産推移グラフの選択欄・前提もラベル横並び。

#893 で属性行（属性ごとに1行）へ変わったため、1280px で
選択欄4つと前提8欄のラベルが入力欄の横に1行で収まり、
属性見出し列の左端がそろい、ページが横にはみ出さないこと、
前提変更が操作できることを実ブラウザで確認する。
"""
from playwright.sync_api import expect

MEASURE = """
() => {
  const rect = (sel) => {
    const r = document.querySelector(sel).getBoundingClientRect();
    return {top: r.top, bottom: r.bottom, left: r.left,
            right: r.right, height: r.height, width: r.width};
  };
  const pairs = [
    "edit-asset", "edit-living", "edit-housing", "edit-tax",
    "edit-start-age", "edit-yield-main", "edit-yield-pension",
    "edit-cash-reserve", "edit-inflation-living-housing",
    "edit-inflation-tax", "edit-pension-age", "edit-contrib-age",
  ].map((id) => ({
    id,
    label: rect('label[for="' + id + '"]'),
    control: rect("#" + id),
  }));
  return {
    pairs,
    headLefts: [...document.querySelectorAll(".attr-head")].map(
      (el) => el.getBoundingClientRect().left),
    helpCount: document.querySelectorAll(
      ".attr-fields .help").length,
    hintCount: document.querySelectorAll(
      ".attr-fields .hint").length,
    scrollWidth: document.documentElement.scrollWidth,
    innerWidth: window.innerWidth,
  };
}
"""


def test_select_and_assumption_labels_beside_inputs_at_1280(
        page, app_server):
    page.set_viewport_size({"width": 1280, "height": 900})
    page.goto(app_server + "/asset-trend-graph")
    expect(page.locator("#combo-switch option")).to_have_count(2)

    m = page.evaluate(MEASURE)

    # 全12項目でラベルが入力欄の左にあり、縦に重なり、1行に収まる。
    for pair in m["pairs"]:
        label, control = pair["label"], pair["control"]
        assert label["right"] <= control["left"], pair["id"]
        assert label["top"] < control["bottom"], pair["id"]
        assert control["top"] < label["bottom"], pair["id"]
        assert label["height"] < 24, pair["id"]
        assert control["width"] >= 80, pair["id"]

    # 属性見出し列の左端がそろう（属性行5行）。
    assert len(m["headLefts"]) == 5
    assert max(m["headLefts"]) - min(m["headLefts"]) < 2

    # ヒントは入力欄の下ではなく「？」に寄せる（#893）。
    assert m["helpCount"] == 7
    assert m["hintCount"] == 0

    # ページが横にはみ出さない。
    assert m["scrollWidth"] <= m["innerWidth"]

    # 前提変更は下書きプレビュー、上書き保存で確定して残る。
    contrib = page.locator("#edit-contrib-age")
    contrib.fill("62")
    with page.expect_response(
            lambda r: "/api/v1/asset-trend-graph/preview" in r.url
            and r.request.method == "POST"):
        contrib.blur()
    page.get_by_role("button", name="上書き保存").click()
    expect(page.locator("#combo-dirty")).to_be_hidden()
    page.reload()
    expect(page.locator("#edit-contrib-age")).to_have_value("62")
