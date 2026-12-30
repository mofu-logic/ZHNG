"""Issue #890: 年次推移表のラベルと列の色（モック案C）の仕様テスト。

見出し横に線見本＋組み合わせ名のラベルを置き（「編集中」は付け
ない）、対象の組み合わせの列だけを系列色で強調する。未保存の
ときは表の近くにも「● 未保存（下書きでプレビュー中）」を出す。
先頭の組み合わせの色は、表の縞・通常の見出しと見分けられる
chart-palette 1番目の紺とする。
"""
API = "/api/v1/asset-trend-graph"


def test_first_combination_color_is_navy(client):
    view = client.get(API).json()
    # chart-palette 1・8番目（紺／錆）。青（3番目）は列の地色が
    # 表の縞とほぼ同じで見分けにくいため使わない。
    assert [c["color"] for c in view["combinations"]] == [
        "#20304d", "#b0562f"]
    assert [s["color"] for s in view["series"]] == [
        "#20304d", "#b0562f"]
    for kpi in view["kpis"]:
        assert [line["color"] for line in kpi["lines"]] == [
            "#20304d", "#b0562f"]


def test_page_has_table_label_controls(client):
    r = client.get("/asset-trend-graph")
    assert r.status_code == 200, r.text
    html = r.text
    assert 'id="table-series-label"' in html
    assert 'id="table-series-name"' in html
    assert 'id="table-dirty"' in html
    assert "● 未保存（下書きでプレビュー中）" in html
    # 系列色の列強調の型（#889）のクラスで列を色付けする。
    assert "series-col-head" in html
    assert "series-col-frame" in html
    assert "色の付いた列" in html
