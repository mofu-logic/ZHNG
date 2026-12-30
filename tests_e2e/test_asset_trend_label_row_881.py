"""Issue #881: 資産推移グラフの選択欄・前提もラベル横並び。

1280px で、選択欄4つと試算の前提8欄のラベルが入力欄の横に
1行で収まり、同じ列の入力欄の左端がそろい、ページが横に
はみ出さないこと、前提変更が操作できることを実ブラウザで
確認する。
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
  const unitOf = (id) => {
    const el = document.getElementById(id).closest(".lg-unit");
    const r = el.getBoundingClientRect();
    return {left: r.left, right: r.right, top: r.top};
  };
  return {
    pairs,
    selectLefts: ["edit-asset", "edit-living", "edit-housing",
                  "edit-tax"].map((id) => rect("#" + id).left),
    assumpUnitLefts: [
      "edit-start-age", "edit-yield-main", "edit-yield-pension",
      "edit-cash-reserve", "edit-inflation-living-housing",
      "edit-inflation-tax", "edit-pension-age", "edit-contrib-age",
    ].map((id) => unitOf(id).left),
    hintLefts: [...document.querySelectorAll(
      ".trend-assump-grid .hint")].map(
        (el) => el.getBoundingClientRect().left),
    hintUnitLefts: ["edit-yield-main", "edit-yield-pension",
                    "edit-cash-reserve"].map((id) => unitOf(id).left),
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

    # 同じ列の入力欄の左端がそろう（選択欄2列・前提2列）。
    s = m["selectLefts"]
    assert abs(s[0] - s[2]) < 2
    assert abs(s[1] - s[3]) < 2
    a = m["assumpUnitLefts"]
    for col in (a[0::2], a[1::2]):
        assert max(col) - min(col) < 2

    # ヒントは入力欄（単位つき）の左端にそろう。
    for hint_left, unit_left in zip(m["hintLefts"],
                                    m["hintUnitLefts"]):
        assert abs(hint_left - unit_left) < 2

    # ページが横にはみ出さない。
    assert m["scrollWidth"] <= m["innerWidth"]

    # 前提変更が効いて再読み込み後も残る。
    contrib = page.locator("#edit-contrib-age")
    contrib.fill("62")
    with page.expect_response(
            lambda r: "/asset-trend-combinations/" in r.url
            and r.request.method == "PUT"):
        contrib.blur()
    page.reload()
    expect(page.locator("#edit-contrib-age")).to_have_value("62")
