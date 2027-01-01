"""KPIカードのグリッド等分割の操作スモークテスト（Issue #906）。

設定画面で1行の表示項目数を1〜5に変え、サマリー最上段で列数と
上下段の幅がそろうこと、「？」がラベルの右隣にあることを
実ブラウザで固定する。
"""


def _card_boxes(page):
    return page.evaluate(
        """() => [...document.querySelectorAll('.kpis-configured .kpi')]
          .map(el => { const r = el.getBoundingClientRect();
            return {x: r.x, y: r.y, width: r.width, height: r.height}; })"""
    )


def _rows(boxes):
    rows = []
    for box in boxes:
        for row in rows:
            if abs(row[0]["y"] - box["y"]) < 2:
                row.append(box)
                break
        else:
            rows.append([box])
    return rows


def test_kpi_grid_equal_division_for_each_column_setting(page, app_server):
    for columns in (1, 2, 3, 4, 5):
        page.goto(app_server + "/settings")
        with page.expect_response(
                lambda r: "/settings/kpi-cards" in r.url
                and r.request.method == "PUT"):
            page.locator("#kpi-columns").select_option(str(columns))
        page.goto(app_server + "/summary")
        boxes = _card_boxes(page)
        assert len(boxes) >= columns + 1, (columns, boxes)
        rows = _rows(boxes)
        # 1行目は設定値どおりの枚数、上下段で幅がそろう。
        assert len(rows[0]) == columns, (columns, rows)
        widths = [round(box["width"], 1) for box in boxes]
        assert max(widths) - min(widths) <= 1, (columns, widths)
        # 最終段の左端は上段の列位置に合う（伸びていない）。
        for box in rows[-1]:
            assert any(abs(box["x"] - top["x"]) <= 1
                       for top in rows[0]), (columns, rows)

    # 「？」はラベルの右隣（カード右端へ寄っていない）。
    # 5項目では長いラベルが折り返すため、既定の3項目で見る。
    page.goto(app_server + "/settings")
    with page.expect_response(
            lambda r: "/settings/kpi-cards" in r.url
            and r.request.method == "PUT"):
        page.locator("#kpi-columns").select_option("3")
    page.goto(app_server + "/summary")
    label = page.evaluate(
        """() => { const k = document.querySelector(
            '.kpis-configured .kpi .k');
          const help = k.querySelector('.help');
          const kr = k.getBoundingClientRect();
          const hr = help.getBoundingClientRect();
          const text = k.childNodes[0];
          const range = document.createRange();
          range.selectNodeContents(text);
          const tr = range.getBoundingClientRect();
          return {gap: hr.x - tr.right, cardRightGap: kr.right - hr.right};
        }"""
    )
    assert label["gap"] <= 12, label
    assert label["cardRightGap"] > 20, label
