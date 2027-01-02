"""Issue #1034: 資産合計・費用合計の見出しから括弧書きを外す。

- 資産と収入画面の合計カード見出しは、現在の資産表示時は
  「資産合計」とし、保存済み資産表示時は合計がどの保存済み
  状態のものか分かるよう「資産合計（保存した名前）」を残す。
- 費用と税金画面の合計カード見出しは「費用合計」とする。
  合計の計算方法と補足文（1年目の…の合計です等）は変えない。
"""


def test_assets_total_label_has_no_current_parenthesis(client, db):
    html = client.get("/assets").text
    # 初期表示（現在の資産）の見出しに括弧書きは無い
    assert '<div class="k" id="asset-total-label">資産合計</div>' in html
    assert "資産合計（現在の資産）" not in html
    # JS の書き換え（updateChrome）でも、現在の資産表示時は
    # 括弧なし、保存済み表示時は「資産合計（保存した名前）」とする
    assert "isCurrent() ? '資産合計'" in html
    assert "'資産合計（' + selectedStateName + '）'" in html


def test_expenses_total_label_has_no_first_year_parenthesis(client, db):
    html = client.get("/expenses").text
    assert '<div class="k">費用合計</div>' in html
    assert "費用合計（1年目）" not in html
    # 補足文は変えない
    assert "1年目の生活費、住居費・個別費用、税・社会保険の合計です。" in html
    assert "一度だけ、初年度以外の費用は含みません。" in html
