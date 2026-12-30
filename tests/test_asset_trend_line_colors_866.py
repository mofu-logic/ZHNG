"""Issue #866: 資産推移グラフの線の色（案A）の仕様テスト。

色は既存 chart-palette（config.INDUSTRY_PALETTE）の中から
色相の離れた5色を、組み合わせの並び順に割り当てる。
グラフ線・「グラフに表示」チェックの線見本・凡例・カード内併記は
同じ割り当てを共通に使うため、API の combinations／series／
kpis の色が一致することを固定する。線種は現行維持。
"""
from app.config import INDUSTRY_PALETTE

API = "/api/v1/asset-trend-graph"
COMBOS = "/api/v1/asset-trend-combinations"

# chart-palette の1・8・5・9・7番目（1始まり）。先頭は年次
# 推移表の列の地色が表の縞と見分けにくい青から紺へ変えた（#890）。
EXPECTED_COLORS = [
    "#20304d", "#b0562f", "#2e8b8b", "#7a5fa0", "#d99a2b"]
EXPECTED_DASHES = ["", "8 6", "14 5 3 5", "2 5", "18 6"]


def test_line_colors_are_thinned_chart_palette(client):
    view = client.get(API).json()
    source_id = view["combinations"][0]["id"]
    for _ in range(3):
        r = client.post(COMBOS, json={
            "source_combination_id": source_id})
        assert r.status_code == 201, r.text
        view = r.json()
    assert len(view["combinations"]) == 5

    # 期待色はすべて chart-palette の定義からの選択である。
    assert all(color in INDUSTRY_PALETTE
               for color in EXPECTED_COLORS)
    assert [c["color"] for c in view["combinations"]] == \
        EXPECTED_COLORS
    assert [c["dash"] for c in view["combinations"]] == \
        EXPECTED_DASHES
    # グラフ線・凡例（series）とカード内併記（kpis）も同じ色。
    assert [s["color"] for s in view["series"]] == EXPECTED_COLORS
    assert [s["dash"] for s in view["series"]] == EXPECTED_DASHES
    for kpi in view["kpis"]:
        assert [line["color"] for line in kpi["lines"]] == \
            EXPECTED_COLORS
        assert [line["dash"] for line in kpi["lines"]] == \
            EXPECTED_DASHES
