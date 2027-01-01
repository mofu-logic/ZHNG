"""Issue #828: 資産・費用画面の行追加・削除で再読み込みしない。

追加・削除はページ全体の再読み込みではなくその場の行挿入・除去で
行う（再読み込みは画面切り替えのクロスフェードとスクロールの
跳びでブレて見える）。描画の実測は
tests_e2e/test_row_add_in_place_828.py が持ち、ここでは配線の
形（雛形の存在・遷移の不在）を固定する。
"""


def test_expenses_add_delete_without_reload(client):
    html = client.get("/expenses").text
    assert "?added=" not in html
    assert "location.reload" not in html
    assert "location.href" not in html
    # 分類ごとに挿入用の行雛形がある（生活費・住居費・個別費用・
    # 税・社会保険）
    assert html.count("<template data-row-template>") == 3
    assert html.count("<p class=\"note\" data-empty-note") == 3


def test_assets_add_delete_without_reload(client):
    html = client.get("/assets").text
    assert "?added=" not in html
    # 保有評価額の取り込みもその場更新になった（#832）
    assert "location.reload" not in html
    assert "location.href" not in html
    # 分類ごとに挿入用の行雛形がある（運用・現金・年金・年間収入）
    assert html.count("<template data-row-template>") == 4
    assert html.count("<p class=\"note\" data-empty-note") == 3
