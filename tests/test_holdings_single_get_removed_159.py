"""Issue #159: 単一保有取得 GET /api/v1/holdings/{id} の廃止を固定する。

仕様（#159、2026-12-02 にろじさんが条件付きデッドコードも削除と決定）:

- GET /api/v1/holdings/{id} は廃止する。存在する保有の id でも
  404 になり、保有行自体は残る。未知の id でも従来どおり 404。
- 同じパスへの DELETE は従来どおり 404 のまま（130c で保有削除は
  廃止済み。GET 廃止に伴ってパス自体が消えても、405 等ではなく
  404 であること）。
- OpenAPI に単一保有取得（get）は載らない。あわせて delete も
  載らないこと（従来どおり）。GET／DELETE の廃止スタブも含め
  パス自体が API から消えるため、キーの有無を前提にせず
  paths.get で受ける形で検証する。
- services.find_holding は削除され、本番・テストのどちらからも
  使われない（導出との等価性検証は tests/test_derivation.py が
  holdings テーブルへの直接クエリで担う）。

Red の確認（想定）: 削除前の現行実装では GET が 200 を返し、
OpenAPI に get が載り、services.find_holding が存在するため、
その3方向のテストは期待した理由で失敗する。DELETE の 404 を
固定するテストは削除前でも通る（従来動作の回帰ピン）。
"""
from conftest import seed_stock_holding


def _holding(db, code="9999", account_type="特定"):
    return db.execute(
        "SELECT * FROM holdings WHERE code = %s AND account_type = %s",
        (code, account_type),
    ).fetchone()


# ------------------------------------------------------- GET の廃止


def test_single_holding_get_is_404_for_existing_holding(client, db):
    seed_stock_holding(db)  # 9999 特定 100 @ 800
    holding = _holding(db)
    assert holding is not None

    r = client.get(f"/api/v1/holdings/{holding['id']}")
    assert r.status_code == 404, r.text
    # 取得できなかっただけで、保有行自体は消えていない。
    assert _holding(db) is not None


def test_single_holding_get_is_404_for_unknown_id(client, db):
    r = client.get("/api/v1/holdings/999999")
    assert r.status_code == 404, r.text


def test_openapi_has_no_single_holding_get(client, db):
    doc = client.get("/openapi.json").json()
    paths = doc["paths"]
    # GET 廃止後はパスの項目自体が消える可能性があるため、
    # キーの有無を前提にせず受ける（delete が載らないことも従来どおり）。
    single = paths.get("/api/v1/holdings/{id}", {})
    assert "get" not in single
    assert "delete" not in single
    # 保有まわりの他の経路は従来どおり残る。
    assert "post" in paths["/api/v1/holdings"]
    assert "get" in paths["/api/v1/holdings/{id}/events"]
    assert "post" in paths["/api/v1/holdings/{id}/align"]


# ------------------------------------------- DELETE は従来どおり 404


def test_single_holding_delete_remains_404_for_existing_holding(
        client, db):
    seed_stock_holding(db)
    holding = _holding(db)
    r = client.delete(f"/api/v1/holdings/{holding['id']}")
    assert r.status_code == 404, r.text
    assert _holding(db) is not None


def test_single_holding_delete_remains_404_for_unknown_id(client, db):
    r = client.delete("/api/v1/holdings/999999")
    assert r.status_code == 404, r.text


# ------------------------------------------------- find_holding の削除


def test_services_no_longer_exposes_find_holding():
    from app import services

    assert not hasattr(services, "find_holding")
