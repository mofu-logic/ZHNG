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
どちらにも価格が無い場合も価格なしで登録できる（2026-12-20
決定：価格が無いこと自体は登録を止める理由にならない。新規上場
で相場表未掲載、売買なし等。一覧では「―」表示で成り立つ）。
プレビューも同じ考え方で価格なし（None）を返し、422 にしない。
価格妥当性ガード（#79）は価格がある場合に異常値を弾くものとして
維持し、一覧の出所に価格があっても異常な取得価格は救済しない。

価格組み合わせ表（取得価格／取得した前日終値／一覧の出所）：
- あり／―／直近終値あり → 直近終値、代替フラグ偽（既存）
- あり／―／価格なし → None、偽（既存）
- あり／―／前日終値代替のみ → 代替値、真
- なし／あり／前日終値代替のみ → 代替値、真（既存）
- なし／あり／直近終値あり → 直近終値、偽
- なし／あり／価格なし → None、偽
- なし／なし／前日終値代替のみ → 代替値、真（既存）
- なし／なし／直近終値あり → 直近終値、偽
- なし／なし／価格なし（スナップショット無し／両方NULL）→ None、偽
- なし／前日終値が0以下／価格なし → None、偽（プレビューも同じ）
- 異常値／―／直近終値あり → ガードで 502、登録しない
- なし／異常な前日終値／直近終値あり → ガードで 502、登録しない
"""
import httpx
from test_candidate_guard_79 import (
    IMPLAUSIBLE_PAGES,
    NO_PRICE_FALLBACK_EQUALS_VOLUME_PAGE,
)
from test_candidate_guard_79 import (
    _named_page_client as _guard_page_client,
)
from test_candidates import _named_fake_client
from test_prev_close_fallback import (
    NO_PRICE_NO_PREV_PAGE,
    NO_PRICE_PAGE,
    _named_page_client,
)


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
    monkeypatch.setattr(httpx, "AsyncClient", _named_fake_client())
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
    monkeypatch.setattr(httpx, "AsyncClient", _named_fake_client())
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
        httpx, "AsyncClient", _named_page_client(NO_PRICE_PAGE)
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
        httpx, "AsyncClient",
        _named_page_client(NO_PRICE_NO_PREV_PAGE),
    )
    r = client.post("/api/v1/candidates", json={"code": "7777"})
    assert r.status_code == 201
    body = r.json()
    assert body["close_price"] == 500.0
    assert body["price_is_prev_close"] is True
    assert _listed(client)["close_price"] == body["close_price"]


def test_register_without_any_price_registers_without_price(
    client, db, monkeypatch
):
    # 取得価格・取得した前日終値・一覧の出所の価格のいずれも
    # 無くても、価格なしで登録できる（2026-12-20決定）。
    monkeypatch.setattr(
        httpx, "AsyncClient",
        _named_page_client(NO_PRICE_NO_PREV_PAGE),
    )
    r = client.post("/api/v1/candidates", json={"code": "7777"})
    assert r.status_code == 201
    body = r.json()
    assert body["close_price"] is None
    assert body["price_is_prev_close"] is False
    assert _listed(client)["close_price"] is None
    assert db.execute(
        "SELECT count(*) c FROM candidates"
    ).fetchone()["c"] == 1


def test_register_without_fetched_price_uses_list_close(
    client, db, monkeypatch
):
    # 取得価格も取得した前日終値も無いが、一覧の出所に直近終値
    # 900 がある場合は登録でき、応答は一覧と同じ 900 になる。
    _seed_snapshot(db, "2026-12-18", 900, prev_close=920)
    monkeypatch.setattr(
        httpx, "AsyncClient",
        _named_page_client(NO_PRICE_NO_PREV_PAGE),
    )
    r = client.post("/api/v1/candidates", json={"code": "7777"})
    assert r.status_code == 201
    body = r.json()
    assert body["close_price"] == 900.0
    assert body["price_is_prev_close"] is False
    assert _listed(client)["close_price"] == body["close_price"]


def test_register_fetched_price_list_prev_close_substitute(
    client, db, monkeypatch
):
    # 取得価格（1000）があっても、一覧の出所が前日終値代替
    # 500 のみなら応答は一覧と同じ 500 で、代替であることを示す。
    _seed_snapshot(db, "2026-12-18", None, prev_close=500)
    monkeypatch.setattr(httpx, "AsyncClient", _named_fake_client())
    r = client.post("/api/v1/candidates", json={"code": "7777"})
    assert r.status_code == 201
    body = r.json()
    assert body["close_price"] == 500.0
    assert body["price_is_prev_close"] is True
    assert _listed(client)["close_price"] == body["close_price"]


def test_register_fetched_prev_close_list_close_wins(
    client, db, monkeypatch
):
    # 取得価格は無く取得した前日終値（3029）があるが、一覧の
    # 出所に直近終値 900 があれば応答は 900 で代替ではない。
    _seed_snapshot(db, "2026-12-18", 900, prev_close=920)
    monkeypatch.setattr(
        httpx, "AsyncClient", _named_page_client(NO_PRICE_PAGE)
    )
    r = client.post("/api/v1/candidates", json={"code": "7777"})
    assert r.status_code == 201
    body = r.json()
    assert body["close_price"] == 900.0
    assert body["price_is_prev_close"] is False
    assert _listed(client)["close_price"] == body["close_price"]


def test_register_fetched_prev_close_only_list_no_price(
    client, db, monkeypatch
):
    # 取得した前日終値（3029）は保存されないため、一覧の出所に
    # 価格が無ければ応答も一覧と同じ価格なしになる。
    monkeypatch.setattr(
        httpx, "AsyncClient", _named_page_client(NO_PRICE_PAGE)
    )
    r = client.post("/api/v1/candidates", json={"code": "7777"})
    assert r.status_code == 201
    body = r.json()
    assert body["close_price"] is None
    assert body["price_is_prev_close"] is False
    assert _listed(client)["close_price"] is None


def test_register_snapshot_without_prices_registers_without_price(
    client, db, monkeypatch
):
    # スナップショット行はあるが終値も前日終値も無い場合も、
    # 価格なしで登録できる。
    _seed_snapshot(db, "2026-12-18", None, prev_close=None)
    monkeypatch.setattr(
        httpx, "AsyncClient",
        _named_page_client(NO_PRICE_NO_PREV_PAGE),
    )
    r = client.post("/api/v1/candidates", json={"code": "7777"})
    assert r.status_code == 201
    body = r.json()
    assert body["close_price"] is None
    assert body["price_is_prev_close"] is False
    assert _listed(client)["close_price"] is None


def test_preview_without_any_price_returns_no_price(
    client, db, monkeypatch
):
    # プレビューも価格なしで返し、422 にしない。登録はしない。
    monkeypatch.setattr(
        httpx, "AsyncClient",
        _named_page_client(NO_PRICE_NO_PREV_PAGE),
    )
    r = client.get("/api/v1/candidates/preview/7777")
    assert r.status_code == 200
    body = r.json()
    assert body["name"] == "テスト候補(株)"
    assert body["close_price"] is None
    assert body["price_is_prev_close"] is False
    assert db.execute(
        "SELECT count(*) c FROM candidates"
    ).fetchone()["c"] == 0


def test_non_positive_prev_close_is_no_price(client, db, monkeypatch):
    # 取得した前日終値が 0 以下なら価格なしとして扱う
    # （プレビュー・登録とも 422 にしない）。
    page = NO_PRICE_PAGE.replace(
        '<span class="_StyledNumber__value_2">3,029</span>',
        '<span class="_StyledNumber__value_2">0</span>',
    )
    monkeypatch.setattr(
        httpx, "AsyncClient", _named_page_client(page)
    )
    r = client.get("/api/v1/candidates/preview/7777")
    assert r.status_code == 200
    assert r.json()["close_price"] is None
    assert r.json()["price_is_prev_close"] is False
    r = client.post("/api/v1/candidates", json={"code": "7777"})
    assert r.status_code == 201
    assert r.json()["close_price"] is None
    assert r.json()["price_is_prev_close"] is False


def test_register_implausible_fetched_price_not_rescued_by_list(
    client, db, monkeypatch
):
    # 価格妥当性ガード（#79）は維持する。一覧の出所に価格が
    # あっても、異常な取得価格は救済せず登録しない。
    _seed_snapshot(db, "2026-12-18", 900, prev_close=920)
    monkeypatch.setattr(
        httpx, "AsyncClient",
        _guard_page_client(IMPLAUSIBLE_PAGES["price_equals_volume"]),
    )
    r = client.post("/api/v1/candidates", json={"code": "7777"})
    assert r.status_code == 502
    assert "implausible quote rejected" in r.json()["detail"]
    assert db.execute(
        "SELECT count(*) c FROM candidates"
    ).fetchone()["c"] == 0


def test_register_implausible_prev_close_not_rescued_by_list(
    client, db, monkeypatch
):
    # 前日終値代替が異常値（出来高と一致）の場合もガードで弾き、
    # 一覧の出所の価格では救済しない。
    _seed_snapshot(db, "2026-12-18", 900, prev_close=920)
    monkeypatch.setattr(
        httpx, "AsyncClient",
        _guard_page_client(NO_PRICE_FALLBACK_EQUALS_VOLUME_PAGE),
    )
    r = client.post("/api/v1/candidates", json={"code": "7777"})
    assert r.status_code == 502
    assert "implausible quote rejected" in r.json()["detail"]
    assert db.execute(
        "SELECT count(*) c FROM candidates"
    ).fetchone()["c"] == 0
