"""候補プレビューAPIの廃止（2026-12-20決定、Issue #441）。

現行UI（購入候補の登録フォーム）の名前解決は汎用の
GET /api/v1/stocks/resolve/{code} を使っており、候補専用の
GET /api/v1/candidates/preview/{code} は利用箇所が無いため廃止する。

このファイルが固定する契約:
- プレビューAPIは存在しない。解決できるコードでも 404 を返し
  （従来は 200 で名前・価格を返した）、形式不正のコードでも
  422 ではなく 404 になる（ルート自体が無い）。
- OpenAPI にもプレビューのパスと応答スキーマ
  （CandidatePreviewOut）が残らない。

プレビュー経由で検証していた振る舞いの移行先:
- 価格妥当性ガード（#79）・前日終値代替・価格なし登録は
  登録経路（POST /api/v1/candidates）のテストで検証する
  （test_candidate_guard_79.py、test_prev_close_fallback.py、
  test_candidate_price_441.py）。
- 名前解決（価格の有無によらない成功・未知コード・形式不正）は
  汎用 resolve API のテストで検証する（同上および
  test_candidates.py、test_stock_resolve_502.py、
  test_fetch_window_137.py）。
"""
import httpx
from test_candidates import _named_fake_client


def test_candidate_preview_endpoint_is_removed(client, db, monkeypatch):
    # 解決できるコードでもプレビューは返らない（ルートが無い）。
    monkeypatch.setattr(httpx, "AsyncClient", _named_fake_client())
    r = client.get("/api/v1/candidates/preview/7777")
    assert r.status_code == 404
    # 形式不正でも 422 ではなく 404（検証するハンドラ自体が無い）。
    assert client.get("/api/v1/candidates/preview/ab").status_code == 404
    assert db.execute(
        "SELECT count(*) c FROM candidates"
    ).fetchone()["c"] == 0


def test_candidate_preview_not_in_openapi(client, db):
    doc = client.get("/openapi.json").json()
    assert "/api/v1/candidates/preview/{code}" not in doc["paths"]
    assert "CandidatePreviewOut" not in doc["components"]["schemas"]
    # 代替の汎用名前解決と登録経路は残る。
    assert "/api/v1/stocks/resolve/{code}" in doc["paths"]
    assert "/api/v1/candidates" in doc["paths"]
