"""Purchase candidates: registration fetch, list/delete, batch
inclusion, and isolation from the dividend master and the summary."""
import asyncio

import httpx
import pytest
from conftest import freeze_fetch_time, seed_stock_holding
from test_fetch import make_fake_client
from test_parse import JP_PAGE

from app import main

_TITLE = (
    "<html><head><title>"
    + "テスト候補(株)" + "【" + "7777" + "】"
    + "：株価・株式情報 - Yahoo!ファイナンス</title></head>"
)
CANDIDATE_PAGE = JP_PAGE.replace("<html>", _TITLE, 1)


def _named_fake_client():
    base = make_fake_client()

    class NamedClient(base):
        async def get(self, url):
            r = await super().get(url)
            if "/7777." in url and r.status_code == 200:
                return type(r)(200, CANDIDATE_PAGE)
            return r

    return NamedClient


@pytest.fixture()
def no_sleep(monkeypatch):
    async def _no_sleep(*a, **k):
        return None

    monkeypatch.setattr(asyncio, "sleep", _no_sleep)
    main._fetch_lock = asyncio.Lock()


def test_candidate_register_fetches_info(client, db, monkeypatch):
    # 価格の出所は相場表取り込み済みのスナップショット（#441）。
    db.execute(
        "INSERT INTO daily_snapshots(code, snap_date, close_price)"
        " VALUES ('7777', '2026-11-25', 1000)")
    db.commit()
    monkeypatch.setattr(httpx, "AsyncClient", _named_fake_client())
    r = client.post("/api/v1/candidates", json={"code": "7777"})
    assert r.status_code == 201
    body = r.json()
    assert body["code"] == "7777"
    assert body["name"] == "テスト候補(株)"
    assert body["close_price"] == 1000.0  # from the seeded snapshot
    assert body["snap_date"] == "2026-11-25"
    # Registered without writing any price store (Issue #137/#441:
    # the listed date/price come from the imported snapshot, which
    # registration must not create or overwrite), and NOT in the
    # dividend/benefit master list (benefit record is 未設定, #605).
    assert db.execute(
        "SELECT count(*) c FROM candidates WHERE code='7777'"
    ).fetchone()["c"] == 1
    snaps = db.execute(
        "SELECT snap_date, close_price FROM daily_snapshots"
        " WHERE code='7777'"
    ).fetchall()
    assert len(snaps) == 1
    assert float(snaps[0]["close_price"]) == 1000
    single = client.get("/api/v1/dividend-benefits/7777")
    assert single.status_code == 200
    assert single.json()["benefit_status"] == "未設定"
    stock = db.execute(
        "SELECT name, market FROM stocks WHERE code='7777'"
    ).fetchone()
    assert stock["name"] == "テスト候補(株)"
    assert stock["market"] == "東証"
    # List endpoint and page show it.
    listed = client.get("/api/v1/candidates").json()
    assert [c["code"] for c in listed] == ["7777"]
    assert listed[0]["close_price"] == 1000.0
    assert listed[0]["snap_date"] == "2026-11-25"
    page = client.get("/candidates").text
    assert "7777" in page and "テスト候補" in page
    assert "https://finance.yahoo.co.jp/quote/7777" in page
    assert "データ数：1件" in page


def test_candidate_duplicate_and_delete(client, db, monkeypatch):
    monkeypatch.setattr(httpx, "AsyncClient", make_fake_client())
    assert client.post(
        "/api/v1/candidates", json={"code": "7778"}
    ).status_code == 201
    r = client.post("/api/v1/candidates", json={"code": "7778"})
    assert r.status_code == 409
    assert client.delete("/api/v1/candidates/7778").status_code == 204
    assert client.delete("/api/v1/candidates/7778").status_code == 404
    assert client.get("/api/v1/candidates").json() == []


def test_candidate_unknown_code_not_registered(client, db, monkeypatch):
    monkeypatch.setattr(
        httpx, "AsyncClient", make_fake_client(fail_codes=("0000",))
    )
    r = client.post("/api/v1/candidates", json={"code": "0000"})
    assert r.status_code == 502
    assert db.execute(
        "SELECT count(*) c FROM candidates"
    ).fetchone()["c"] == 0
    # Bad code shapes are rejected before any fetch.
    assert client.post(
        "/api/v1/candidates", json={"code": "ab"}
    ).status_code == 422
    assert client.post(
        "/api/v1/candidates", json={"code": "12-4"}
    ).status_code == 422


def test_batch_includes_candidates_without_master_pollution(
    client, db, monkeypatch, no_sleep
):
    freeze_fetch_time(monkeypatch)
    seed_stock_holding(db)  # holding 9999 with a master row
    db.execute(
        "INSERT INTO stocks(code, name, market)"
        " VALUES ('7777', '候補', '東証')"
    )
    db.execute("INSERT INTO candidates(code) VALUES ('7777')")
    # 候補のスナップショットは相場表取り込みが作り、夜間バッチは
    # J-Quants配当予想をその最新行へ反映する（#502）。
    db.execute(
        "INSERT INTO daily_snapshots(code, snap_date, close_price)"
        " VALUES ('7777', '2026-11-25', 1000)")
    db.commit()
    from app.jquants_fins import (
        ensure_jquants_schema, parse_fins_payload, store_rows)
    ensure_jquants_schema(db)
    store_rows(db, parse_fins_payload({"data": [{
        "DiscNo": "TEST-7777", "Code": "77770",
        "DiscDate": "2026-09-24", "DiscTime": "15:00",
        "DocType": "FYFinancialStatements_Consolidated_JP",
        "CurPerType": "FY", "CurFYSt": "2026-04-01",
        "CurFYEn": "2027-03-31", "NxtFYSt": "2027-04-01",
        "NxtFYEn": "2028-03-31", "FSales": "1000000000",
        "FOP": "100000000", "FNP": "70000000", "FEPS": "100",
        "FDivAnn": "50"}]}))
    db.commit()
    monkeypatch.setattr(httpx, "AsyncClient", make_fake_client())
    asyncio.run(main.fetch_all("batch"))
    run = db.execute("SELECT * FROM fetch_runs").fetchone()
    assert run["total_count"] == 2  # holding + candidate
    assert run["ok_count"] == 2
    snap = db.execute(
        "SELECT dividend_forecast FROM daily_snapshots"
        " WHERE code='7777'").fetchone()
    assert float(snap["dividend_forecast"]) == 50.0
    # The batch does not put the candidate in the master list
    # (no あり benefit record) and records no dividend change.
    assert db.execute(
        "SELECT count(*) c FROM benefits"
        " WHERE code='7777' AND benefit_status='あり'"
    ).fetchone()["c"] == 0
    assert db.execute(
        "SELECT count(*) c FROM dividend_changes WHERE code='7777'"
    ).fetchone()["c"] == 0


def test_summary_counts_holdings_only(client, db):
    seed_stock_holding(db, dividend=None, price=None)
    db.execute(
        "INSERT INTO stocks(code, name, market)"
        " VALUES ('7777', '候補', '東証')"
    )
    db.execute("INSERT INTO candidates(code) VALUES ('7777')")
    # Holding is flat, the candidate doubled: summary must ignore it.
    db.execute(
        "INSERT INTO daily_snapshots(code, snap_date, close_price, prev_close)"
        " VALUES ('9999', '2026-11-25', 100, 100),"
        " ('7777', '2026-11-25', 200, 100)"
    )
    db.commit()
    page = client.get("/summary").text
    assert "値上がり銘柄数：0銘柄" in page
    assert "変わらず銘柄数：1銘柄" in page
    assert "7777" not in page


def test_candidate_name_resolution_via_stock_resolve(
    client, db, monkeypatch
):
    # 登録フォームの名前解決は汎用 resolve API（候補プレビュー
    # APIは廃止。test_candidate_preview_removal_441.py）。
    monkeypatch.setattr(httpx, "AsyncClient", _named_fake_client())
    r = client.get("/api/v1/stocks/resolve/7777")
    assert r.status_code == 200
    assert r.json() == {"code": "7777", "name": "テスト候補(株)"}
    # Name resolution alone must not register anything.
    assert db.execute(
        "SELECT count(*) c FROM candidates"
    ).fetchone()["c"] == 0
    assert db.execute(
        "SELECT count(*) c FROM stocks WHERE code='7777'"
    ).fetchone()["c"] == 0
    # The page carries the name-resolution slot and the shared dialog.
    page = client.get("/candidates").text
    assert 'id="candidate-preview"' in page
    assert "showDialog" in page


def test_candidate_name_resolution_not_found(client, db, monkeypatch):
    monkeypatch.setattr(
        httpx, "AsyncClient", make_fake_client(fail_codes=("0000",))
    )
    assert client.get("/api/v1/stocks/resolve/0000").status_code == 404
    assert client.get("/api/v1/stocks/resolve/ab").status_code == 422


def test_candidate_update_and_target_alert(client, db, monkeypatch):
    # 現在値は取り込み済みスナップショットの終値から読む（#441）。
    db.execute(
        "INSERT INTO daily_snapshots(code, snap_date, close_price)"
        " VALUES ('7777', '2026-11-25', 1000)")
    db.commit()
    monkeypatch.setattr(httpx, "AsyncClient", _named_fake_client())
    client.post("/api/v1/candidates", json={"code": "7777"})  # close 1000
    r = client.put(
        "/api/v1/candidates/7777",
        json={"policy": "配当・優待", "memo": "決算を見る",
              "target_price": 1200},
    )
    assert r.status_code == 200
    body = r.json()
    assert body["policy"] == "配当・優待"
    assert body["memo"] == "決算を見る"
    assert body["target_price"] == 1200.0
    assert body["reached"] is True  # 1000 <= 1200
    row = db.execute(
        "SELECT j.policy, j.memo, j.target_price FROM candidates c"
        " LEFT JOIN stock_judgments j ON j.code = c.code"
        " WHERE c.code='7777'"
    ).fetchone()
    assert row["policy"] == "配当・優待" and row["memo"] == "決算を見る"
    # Reached candidates are surfaced on the summary tab.
    summary = client.get("/summary").text
    assert "希望購入価格に到達した購入候補" in summary
    assert "7777" in summary
    # Raising the bar above the close clears both flags.
    r = client.put(
        "/api/v1/candidates/7777",
        json={"policy": "配当・優待", "memo": None, "target_price": 800},
    )
    assert r.json()["reached"] is False
    # /summary では節は常時表示され、空状態で到達候補がないことを示す。
    summary = client.get("/summary").text
    assert "希望購入価格に到達した購入候補" in summary
    assert "希望購入価格に到達した購入候補はまだありません。" in summary
    # Unknown candidate / invalid target price.
    assert client.put(
        "/api/v1/candidates/7779", json={"policy": None}
    ).status_code == 404
    assert client.put(
        "/api/v1/candidates/7777", json={"target_price": -1}
    ).status_code == 422


def test_candidate_partial_update_keeps_unspecified_fields(
    client, db, monkeypatch
):
    # 現在値は取り込み済みスナップショットの終値から読む（#441）。
    db.execute(
        "INSERT INTO daily_snapshots(code, snap_date, close_price)"
        " VALUES ('7777', '2026-11-25', 1000)")
    db.commit()
    monkeypatch.setattr(httpx, "AsyncClient", _named_fake_client())
    client.post("/api/v1/candidates", json={"code": "7777"})  # close 1000
    r = client.put(
        "/api/v1/candidates/7777",
        json={"policy": "配当・優待", "memo": "決算を見る",
              "target_price": 1200},
    )
    assert r.status_code == 200
    # Sending only one field must keep the rest (partial update).
    r = client.put(
        "/api/v1/candidates/7777", json={"memo": "新しいメモ"}
    )
    assert r.status_code == 200
    body = r.json()
    assert body["memo"] == "新しいメモ"
    assert body["policy"] == "配当・優待"
    assert body["target_price"] == 1200.0
    assert body["reached"] is True  # 1000 <= 1200 still holds
    row = db.execute(
        "SELECT j.policy, j.memo, j.target_price FROM candidates c"
        " LEFT JOIN stock_judgments j ON j.code = c.code"
        " WHERE c.code='7777'"
    ).fetchone()
    assert row["policy"] == "配当・優待"
    assert row["memo"] == "新しいメモ"
    assert float(row["target_price"]) == 1200.0


def test_candidate_explicit_null_clears_only_that_field(
    client, db, monkeypatch
):
    # 現在値は取り込み済みスナップショットの終値から読む（#441）。
    db.execute(
        "INSERT INTO daily_snapshots(code, snap_date, close_price)"
        " VALUES ('7777', '2026-11-25', 1000)")
    db.commit()
    monkeypatch.setattr(httpx, "AsyncClient", _named_fake_client())
    client.post("/api/v1/candidates", json={"code": "7777"})  # close 1000
    client.put(
        "/api/v1/candidates/7777",
        json={"policy": "配当・優待", "memo": "決算を見る",
              "target_price": 1200},
    )
    # An explicit null clears that field, and only that field.
    r = client.put("/api/v1/candidates/7777", json={"memo": None})
    assert r.status_code == 200
    body = r.json()
    assert body["memo"] is None
    assert body["policy"] == "配当・優待"
    assert body["target_price"] == 1200.0
    assert body["reached"] is True
    row = db.execute(
        "SELECT j.policy, j.memo, j.target_price FROM candidates c"
        " LEFT JOIN stock_judgments j ON j.code = c.code"
        " WHERE c.code='7777'"
    ).fetchone()
    assert row["memo"] is None
    assert row["policy"] == "配当・優待"
    assert float(row["target_price"]) == 1200.0


def test_candidate_empty_update_keeps_all_fields(client, db, monkeypatch):
    # 現在値は取り込み済みスナップショットの終値から読む（#441）。
    db.execute(
        "INSERT INTO daily_snapshots(code, snap_date, close_price)"
        " VALUES ('7777', '2026-11-25', 1000)")
    db.commit()
    monkeypatch.setattr(httpx, "AsyncClient", _named_fake_client())
    client.post("/api/v1/candidates", json={"code": "7777"})  # close 1000
    client.put(
        "/api/v1/candidates/7777",
        json={"policy": "配当・優待", "memo": "決算を見る",
              "target_price": 1200},
    )
    # An empty body names no field at all: the update degenerates to
    # an existence check and the row must come back unchanged.
    r = client.put("/api/v1/candidates/7777", json={})
    assert r.status_code == 200
    body = r.json()
    assert body["policy"] == "配当・優待"
    assert body["memo"] == "決算を見る"
    assert body["target_price"] == 1200.0
    assert body["reached"] is True  # 1000 <= 1200 still holds
    row = db.execute(
        "SELECT j.policy, j.memo, j.target_price FROM candidates c"
        " LEFT JOIN stock_judgments j ON j.code = c.code"
        " WHERE c.code='7777'"
    ).fetchone()
    assert row["policy"] == "配当・優待"
    assert row["memo"] == "決算を見る"
    assert float(row["target_price"]) == 1200.0
    # The existence check still applies: unknown code is a 404.
    assert client.put(
        "/api/v1/candidates/7779", json={}
    ).status_code == 404


def test_candidate_long_memo_truncated_with_hover(client, db, monkeypatch):
    monkeypatch.setattr(httpx, "AsyncClient", _named_fake_client())
    client.post("/api/v1/candidates", json={"code": "7777"})
    memo = "これはテスト用の長いメモです。決算内容を確認してから判断します。"
    client.put(
        "/api/v1/candidates/7777",
        json={"policy": None, "memo": memo, "target_price": None},
    )
    page = client.get("/candidates").text
    # The cell shows only the first 20 chars; the full text rides in
    # the hover tooltip attribute.
    assert memo[:20] + "…" in page
    assert 'data-tip="' + memo + '"' in page
    assert "memo-tip" in page


def test_candidate_page_editor_and_sorting(client, db):
    page = client.get("/candidates").text
    # The policy editor is three checkboxes.
    for part in ("値上がり", "配当", "優待"):
        assert part in page
    assert "POLICY_PARTS" in page
    # Sortable columns and the shortened dividend header.
    assert 'data-sort="dividend_yield"' in page
    assert 'data-column-label="配当利回り"' in page
    # 1株配当（会社予想）は表から外した（#956、CSVには残る）。
    assert "1株配当（会社予想）" not in page


def test_candidate_page_date_cell_uses_nowrap_class(client, db, monkeypatch):
    monkeypatch.setattr(httpx, "AsyncClient", make_fake_client())
    client.post("/api/v1/candidates", json={"code": "7777"})
    db.execute(
        "INSERT INTO stock_judgments(code, judgment_updated_on)"
        " VALUES ('7777', DATE '2026-12-01')"
        " ON CONFLICT(code) DO UPDATE SET"
        " judgment_updated_on = EXCLUDED.judgment_updated_on"
    )
    db.commit()
    page = client.get("/candidates").text
    # The judgment date cell carries the .date (white-space: nowrap)
    # class so the date never wraps onto two lines.
    assert '<td class="date">2026-12-01</td>' in page
