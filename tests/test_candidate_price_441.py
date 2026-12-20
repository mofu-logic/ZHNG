"""Issue #441: 購入候補登録の応答価格を一覧表示と揃える。

一覧表示の現在値の出所は、取り込み済みスナップショット由来の
current_prices（直近の終値）で、終値が一度も無ければ最新
スナップショットの前日終値を代替表示する（list_candidate_rows）。
登録は価格を保存しないため、取得した価格（fetch_one_quote）を
そのまま応答に載せると、保存されない価格が返り一覧と食い違う。

登録応答の close_price は一覧と同じ出所の値とし、
price_is_prev_close は応答価格が前日終値の代替である場合にだけ
真とする。一覧の出所に価格が無ければ応答も価格なし（None）と
し、取得価格が無くても一覧の出所に価格があれば登録できる。
どちらにも価格が無い場合は従来どおり 422 で登録しない。
"""
from test_candidates import _named_fake_client
from test_prev_close_fallback import (
    NO_PRICE_NO_PREV_PAGE,
    NO_PRICE_PAGE,
    _named_page_client,
)

from app import main


def _seed_snapshot(db, snap_date, close_price, prev_close=None):
    db.execute(
        "INSERT INTO daily_snapshots(code, snap_date, close_price,"
        " prev_close) VALUES ('7777', %s, %s, %s)",
        (snap_date, close_price, prev_close),
    )
    db.commit()


def _listed(client):
    listed = client.get("/api/v1/candidates").json()
    assert [c["code"] for c in listed] == ["7777"]
    return listed[0]


def test_register_response_price_matches_list_earlier_close(
    client, db, monkeypatch
):
    # 直近行の終値は無く、それより前の終値 900 が一覧の現在値。
    # 取得価格（フェイクページの 1000）ではなく 900 を返す。
    _seed_snapshot(db, "2026-12-17", 900, prev_close=920)
    _seed_snapshot(db, "2026-12-18", None, prev_close=950)
    monkeypatch.setattr(main.httpx, "AsyncClient", _named_fake_client())
    r = client.post("/api/v1/candidates", json={"code": "7777"})
    assert r.status_code == 201
    body = r.json()
    assert body["close_price"] == 900.0
    assert body["price_is_prev_close"] is False
    assert _listed(client)["close_price"] == body["close_price"]


def test_register_response_price_none_when_list_has_no_price(
    client, db, monkeypatch
):
    # スナップショットが無ければ一覧の現在値は価格なし。取得価格
    # （1000）は保存されないため、応答も価格なしに揃える。
    monkeypatch.setattr(main.httpx, "AsyncClient", _named_fake_client())
    r = client.post("/api/v1/candidates", json={"code": "7777"})
    assert r.status_code == 201
    body = r.json()
    assert body["close_price"] is None
    assert body["price_is_prev_close"] is False
    assert _listed(client)["close_price"] is None


def test_register_response_price_is_list_prev_close(
    client, db, monkeypatch
):
    # 終値が一度も無く前日終値 500 だけある場合、一覧は 500 を
    # 代替表示する。取得した前日終値（3029）ではなく 500 を返し、
    # 前日終値代替であることを示す。
    _seed_snapshot(db, "2026-12-18", None, prev_close=500)
    monkeypatch.setattr(
        main.httpx, "AsyncClient", _named_page_client(NO_PRICE_PAGE)
    )
    r = client.post("/api/v1/candidates", json={"code": "7777"})
    assert r.status_code == 201
    body = r.json()
    assert body["close_price"] == 500.0
    assert body["price_is_prev_close"] is True
    assert _listed(client)["close_price"] == body["close_price"]


def test_register_without_fetched_price_uses_list_price(
    client, db, monkeypatch
):
    # 取得価格も取得した前日終値も無いが、一覧の出所に前日終値
    # 500 がある場合は登録でき、応答は一覧と同じ 500 になる。
    _seed_snapshot(db, "2026-12-18", None, prev_close=500)
    monkeypatch.setattr(
        main.httpx, "AsyncClient",
        _named_page_client(NO_PRICE_NO_PREV_PAGE),
    )
    r = client.post("/api/v1/candidates", json={"code": "7777"})
    assert r.status_code == 201
    body = r.json()
    assert body["close_price"] == 500.0
    assert body["price_is_prev_close"] is True
    assert _listed(client)["close_price"] == body["close_price"]


def test_register_without_any_price_is_422(client, db, monkeypatch):
    # 取得価格・取得した前日終値・一覧の出所の価格のいずれも
    # 無ければ従来どおり 422 で、登録しない。
    monkeypatch.setattr(
        main.httpx, "AsyncClient",
        _named_page_client(NO_PRICE_NO_PREV_PAGE),
    )
    r = client.post("/api/v1/candidates", json={"code": "7777"})
    assert r.status_code == 422
    assert db.execute(
        "SELECT count(*) c FROM candidates"
    ).fetchone()["c"] == 0
