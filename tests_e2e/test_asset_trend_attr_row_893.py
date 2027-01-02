"""Issue #893: 資産推移グラフの入力欄を属性ごとに1行にする。

1280px で、属性見出し5行（組み合わせ／使う保存／運用／費用／
年金）に項目が横に詰まり、入力欄が短い固定幅で、ページが横に
はみ出さないこと。組み合わせのボタンは2行になるとき編集対象と
同じ位置（項目列の左端）から左寄せになること。短縮ラベルと
「？」ヒント、前提変更→下書き→上書き保存の操作を通す。
"""
from playwright.sync_api import expect

MEASURE = """
() => {
  const rect = (sel) => {
    const r = document.querySelector(sel).getBoundingClientRect();
    return {top: r.top, bottom: r.bottom, left: r.left,
            right: r.right, width: r.width, height: r.height};
  };
  const rows = [...document.querySelectorAll('.attr-row')].map((row) => {
    const head = row.querySelector('.attr-head');
    const fields = row.querySelector('.attr-fields');
    const centers = [...fields.children]
      .filter((el) => el.getBoundingClientRect().width > 0)
      .map((el) => {
        const r = el.getBoundingClientRect();
        return r.top + r.height / 2;
      }).sort((a, b) => a - b);
    let lines = 0;
    let lineCenter = -Infinity;
    for (const c of centers) {
      if (c - lineCenter > 18) { lines++; lineCenter = c; }
    }
    return {
      head: head.textContent.trim(),
      headRect: rect('.attr-row .attr-head'),
      headLeft: head.getBoundingClientRect().left,
      headWidth: head.getBoundingClientRect().width,
      fieldsLeft: fields.getBoundingClientRect().left,
      lines,
    };
  });
  return {
    rows,
    widths: {
      combo: rect('#combo-switch').width,
      name: rect('#combo-name').width,
      asset: rect('#edit-asset').width,
      age: rect('#edit-start-age').width,
      yieldMain: rect('#edit-yield-main').width,
      cash: rect('#edit-cash-reserve').width,
    },
    comboLabel: rect('label[for="combo-switch"]'),
    comboSelect: rect('#combo-switch'),
    addButton: rect('#add-combo'),
    scrollWidth: document.documentElement.scrollWidth,
    innerWidth: window.innerWidth,
  };
}
"""


def test_attribute_rows_at_1280(page, app_server):
    page.set_viewport_size({"width": 1280, "height": 900})
    page.goto(app_server + "/asset-trend-graph")
    expect(page.locator("#combo-switch option")).to_have_count(2)

    m = page.evaluate(MEASURE)

    # 属性見出し5行が順に並び、見出し列は84pxで左端がそろう。
    assert [r["head"] for r in m["rows"]] == [
        "組み合わせ", "使う保存", "運用", "費用", "年金"]
    for row in m["rows"]:
        assert abs(row["headWidth"] - 84) < 2, row
        assert abs(row["headLeft"] - m["rows"][0]["headLeft"]) < 2, row
        assert abs(row["fieldsLeft"]
                   - m["rows"][0]["fieldsLeft"]) < 2, row
    # 費用・年金は1行、他は折り返しても2行まで。
    lines = {r["head"]: r["lines"] for r in m["rows"]}
    assert lines["費用"] == 1, lines
    assert lines["年金"] == 1, lines
    for head in ("組み合わせ", "使う保存", "運用"):
        assert lines[head] <= 2, lines

    # 入力欄は短い固定幅（上限どおり、1280pxでは縮まない）。
    assert abs(m["widths"]["combo"] - 220) < 2
    assert abs(m["widths"]["name"] - 200) < 2
    assert abs(m["widths"]["asset"] - 190) < 2
    assert abs(m["widths"]["age"] - 80) < 2
    assert abs(m["widths"]["yieldMain"] - 90) < 2
    assert abs(m["widths"]["cash"] - 130) < 2

    # ページが横にはみ出さない。
    assert m["scrollWidth"] <= m["innerWidth"]

    # ボタンが2行目にある場合は、編集対象と同じ位置
    # （項目列の左端）から左寄せになる。
    if m["addButton"]["top"] > m["comboSelect"]["bottom"]:
        assert abs(m["addButton"]["left"]
                   - m["rows"][0]["fieldsLeft"]) < 2

    # 短縮ラベルで引ける。
    for label in ("編集対象", "利回り（運用・現金）", "利回り（年金）",
                  "生活・住居・個別費用の上昇率",
                  "公的年金の受給開始", "確定拠出・iDeCo終了年齢"):
        expect(page.get_by_label(label, exact=True)).to_be_visible()

    # ヒントは「？」に寄せ、入力欄の下のヒント文は無い。
    tips = page.locator(".attr-fields .help")
    expect(tips).to_have_count(7)
    tip_texts = [tips.nth(i).get_attribute("data-tip")
                 for i in range(7)]
    assert "「維持する現金枠」を除いた分に掛けます。" in tip_texts
    assert "緊急時に備えて常に確保しておくお金です。\n" \
        "運用利回りの対象外です。" in tip_texts
    expect(page.locator(".attr-fields .hint")).to_have_count(0)

    # 操作：前提変更は下書きプレビュー、上書き保存で確定し残る。
    yield_main = page.get_by_label("利回り（運用・現金）", exact=True)
    yield_main.fill("5")
    with page.expect_response(
            lambda r: "/api/v1/asset-trend-graph/preview" in r.url
            and r.request.method == "POST"):
        yield_main.blur()
    expect(page.locator("#combo-dirty")).to_be_visible()
    page.get_by_role("button", name="上書き保存").click()
    expect(page.locator("#combo-dirty")).to_be_hidden()
    page.reload()
    expect(page.locator("#combo-switch option")).to_have_count(2)
    expect(page.get_by_label(
        "利回り（運用・現金）", exact=True)).to_have_value("5")
