"""Issue #252 レビュー要対応1の回帰テスト。

利用者に返るエラーメッセージに内部名「優待ステータス」を出さないこと
（Issue #252 項目2、DESIGN.md 第12節）。ページ HTML だけでなく
API の 422 応答文も検査対象にする。
"""

from conftest import seed_stock_holding


def test_transition_error_message(client, db):
    seed_stock_holding(db, code="9999", benefit=5000)
    db.execute("UPDATE benefits SET benefit_status='廃止' WHERE code='9999'")
    db.commit()
    r = client.put("/api/v1/dividend-benefits/9999", json={"benefit_status": "なし"})
    assert r.status_code == 422
    assert "優待ステータス" not in r.text
    assert "優待は「廃止」から「なし」へ変更できません" in r.text


def test_invalid_value_error_message(client, db):
    seed_stock_holding(db, code="9999", benefit=5000)
    r = client.put("/api/v1/dividend-benefits/9999", json={"benefit_status": "不明"})
    assert r.status_code == 422
    assert "優待ステータス" not in r.text
    assert "優待は未設定・なし・あり・廃止のいずれかを指定してください" in r.text
