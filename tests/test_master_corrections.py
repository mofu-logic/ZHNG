"""優待レコードの削除操作が無いこと（#614、#956 で画面削除後も維持）。

配当・優待マスタ画面は #956 で削除し、優待の確認と編集は保有銘柄
一覧・購入候補の優待モードへ移した（test_common_view_956.py）。
優待レコード自体を消す操作は無く、状態を「廃止」等へ変えることで
一覧から外す。
"""
from conftest import seed_stock_holding


def test_delete_master_api_is_not_accepted(client, db):
    seed_stock_holding(db, code="4001", name="未保有銘柄")
    db.commit()
    r = client.delete("/api/v1/dividend-benefits/4001")
    assert r.status_code in (404, 405), r.text
    # 優待レコードは消えずに残る。
    assert client.get("/api/v1/dividend-benefits/4001").status_code == 200
