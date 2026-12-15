"""Issue #472 続き: AI相談の経過秒数は開始ボタンを押した時点から数える。

仕様:
- 経過秒数の起点は、利用者が開始ボタン（「AIに相談」）を押した時点。
  相談作成中の待ち時間（EDINET・国債利回りの取得で最大約10秒）も
  経過に含める。相談レコードが作られた時点から数え直さない。
- 履歴の部分更新やページ再読み込みでも経過時間が戻って見えない
  （PR #475 の向きを壊さない）。起点はサーバ側に残り、部分更新・
  再読み込みのたびに同じ起点が使われる。ブラウザの時計を起点に
  しない。
- 完了時・取消時に記録される所要時間（elapsed_seconds）も同じ
  起点から数える。実行中表示が作成待ちを含んで進んだのに、確定
  した所要時間だけ作成待ちを除いて小さくなる、という戻りを作らない。
- 画面の見た目・文言は変えない（「回答作成中」「経過 m:ss」のまま）。
- 起点の記録が無い既存の実行中レコードでも、表示が壊れたり
  経過が負になったりしない（従来どおりレコード作成時点から数える）。

実装方式は固定しない。起点時刻を列に残す、作成時刻そのものを
開始時点にする、レコードを先に作る等、いずれでもよい。ここでは
振る舞いだけを固定する。

作成待ちの再現: 文脈取得（国債・EDINET）の差し替え境界を
WAIT_SECONDS だけ遅らせ、相談作成にその時間かかる状況を作る。
実ネットワークには依存しない。判定のしきい値は待ち時間より
十分小さく取り、実行環境の揺れで合否が変わらないようにする。

Red の確認（想定）: 現行は相談レコード作成時点（文脈取得の後）
を起点にするため、作成待ちを含む3件（実行中表示・取消・完了）が
「起点が作成待ちの分だけ遅い／所要時間が作成待ちを含まない」
理由で失敗する。起点の安定性と既存レコードの2件は回帰ガードで、
現行でも合格する想定。セットアップ由来のエラーでは失敗しないこと。
"""

import json
import re
import time
from datetime import date

import httpx

from app.core import ai_context
from conftest import seed_settings, seed_stock_holding

CODE = "9999"
CONSULT_URL = "/api/v1/ai-consultations"
# 相談作成中の待ち時間の再現（実物は最大約10秒。テストでは短くする）。
WAIT_SECONDS = 1.4
# 起点が「押した時点」からずれていてよい上限。作成待ちより十分小さい。
ORIGIN_TOLERANCE_MS = 600
# 所要時間に作成待ちが含まれていれば超えるはずの下限。
ELAPSED_FLOOR_SECONDS = 1.0


def _seed_prereqs(db):
    seed_stock_holding(db, code=CODE)
    seed_settings(db)
    conn = db.execute(
        "INSERT INTO ai_connections(name, endpoint, model)"
        " VALUES ('テスト接続', 'https://ai.example.test/v1', 'm1')"
        " RETURNING id").fetchone()
    skill = db.execute(
        "INSERT INTO ai_skills(markdown) VALUES (%s) RETURNING id",
        ("---\nname: s\ndescription: d\n---\n\nスキル本文\n",)).fetchone()
    db.commit()
    return skill["id"], conn["id"]


def _patch_fetchers(monkeypatch, wait_seconds):
    """文脈取得（国債・EDINET）を wait_seconds 遅らせる。"""
    def slow_jgb(*args, **kwargs):
        time.sleep(wait_seconds)
        return {"reference_date": date(2026, 12, 10),
                "yield_percent": 1.234,
                "source_url": "https://example.test/jgb.csv",
                "fallback": False}

    def slow_edinet(code, **kwargs):
        time.sleep(wait_seconds)
        return {"status": "ok", "stock_code": code,
                "text": "財務系列テスト本文", "reason": None}

    monkeypatch.setattr(
        ai_context, "fetch_latest_jgb_10y_yield", slow_jgb, raising=False)
    monkeypatch.setattr(
        ai_context, "fetch_financial_series", slow_edinet, raising=False)


def _stop_background(monkeypatch):
    import app.routes.ai_consultations as routes
    monkeypatch.setattr(
        routes, "run_consultation", lambda *args, **kwargs: None)


def _start_consultation(client, skill_id, connection_id):
    """開始ボタンを押す操作。押した時点（送信直前）の epoch ms も返す。"""
    pressed_ms = time.time() * 1000
    r = client.post(CONSULT_URL, json={
        "code": CODE, "skill_id": skill_id,
        "connection_id": connection_id, "request": ""})
    assert r.status_code in (200, 201), r.text
    return pressed_ms, r.json()["id"]


def _elapsed_start_ms(html):
    m = re.search(r'data-elapsed-start="(\d+)"', html)
    assert m, f"data-elapsed-start がありません:\n{html}"
    return int(m.group(1))


def _elapsed_text_seconds(html):
    m = re.search(r"経過\s+(\d+):(\d{2})", html)
    assert m, f"経過時間の表示がありません:\n{html}"
    return int(m.group(1)) * 60 + int(m.group(2))


def _history_html(client):
    r = client.get(f"/stocks/{CODE}/ai-consultations/rows")
    assert r.status_code == 200, r.text
    return r.text


# ------------------------------------------------------- 実行中表示の起点

def test_running_elapsed_origin_is_button_press_not_record_creation(
        client, db, monkeypatch):
    _patch_fetchers(monkeypatch, WAIT_SECONDS)
    _stop_background(monkeypatch)
    skill_id, connection_id = _seed_prereqs(db)

    pressed_ms, cid = _start_consultation(client, skill_id, connection_id)

    history = _history_html(client)
    # 見た目・文言は変えない
    assert "回答作成中" in history
    start_ms = _elapsed_start_ms(history)

    # 相談ページ（再読み込み相当）でも同じ起点を使う
    page = client.get(f"/consultations/{cid}")
    assert page.status_code == 200, page.text
    assert _elapsed_start_ms(page.text) == start_ms

    # 起点は開始ボタンを押した時点。相談作成中の待ち
    # （WAIT_SECONDS）の分だけ後ろにずれてはいけない。
    assert start_ms <= pressed_ms + ORIGIN_TOLERANCE_MS, (
        f"経過時間の起点が開始ボタンを押した時点より"
        f"{(start_ms - pressed_ms) / 1000:.2f}秒遅れています。"
        f"相談作成中の待ち時間（文脈取得 {WAIT_SECONDS}秒）が"
        "経過に含まれていません")
    # 逆に、押した時点より大きく前を起点にしてもいけない
    assert start_ms >= pressed_ms - 1000, (
        "経過時間の起点が開始ボタンを押した時点より前にあります")

    # サーバ描画の初期値も作成待ちを含んでいる
    assert _elapsed_text_seconds(history) >= 1, (
        "履歴の経過時間の初期値に相談作成中の待ち時間が"
        "含まれていません")


def test_elapsed_origin_stable_across_partial_updates_and_reload(
        client, db, monkeypatch):
    """回帰ガード（PR #475）: 部分更新・再読み込みで起点が動かない。"""
    _patch_fetchers(monkeypatch, 0)
    _stop_background(monkeypatch)
    skill_id, connection_id = _seed_prereqs(db)

    pressed_ms, cid = _start_consultation(client, skill_id, connection_id)

    first = _elapsed_start_ms(_history_html(client))
    second = _elapsed_start_ms(_history_html(client))
    page = client.get(f"/consultations/{cid}")
    assert page.status_code == 200, page.text
    assert second == first, "履歴の部分更新で経過時間の起点が動きました"
    assert _elapsed_start_ms(page.text) == first, (
        "ページ再読み込みで経過時間の起点が動きました")
    assert pressed_ms - 1000 <= first <= pressed_ms + 5000


def test_existing_running_record_without_origin_still_displays(
        client, db):
    """回帰ガード: 起点の記録が無い既存レコードでも表示が壊れない。"""
    seed_stock_holding(db, code=CODE)
    inserted_ms = time.time() * 1000
    db.execute(
        "INSERT INTO ai_consultations(code, skill_name, skill_markdown,"
        " connection_name, model, context, request, status)"
        " VALUES (%s, '既存スキル', 'スキル本文', 'テスト接続', 'm1',"
        " '文脈', '要望', 'running')",
        (CODE,))
    db.commit()

    history = _history_html(client)
    assert "回答作成中" in history
    start_ms = _elapsed_start_ms(history)
    assert inserted_ms - 2000 <= start_ms <= inserted_ms + 5000
    assert _elapsed_text_seconds(history) >= 0


# ------------------------------------------------- 確定した所要時間の起点

def test_cancel_elapsed_includes_creation_wait(client, db, monkeypatch):
    _patch_fetchers(monkeypatch, WAIT_SECONDS)
    _stop_background(monkeypatch)
    skill_id, connection_id = _seed_prereqs(db)

    _pressed_ms, cid = _start_consultation(client, skill_id, connection_id)
    r = client.post(f"{CONSULT_URL}/{cid}/cancel")
    assert r.status_code == 200, r.text
    elapsed = r.json()["elapsed_seconds"]
    assert elapsed is not None and elapsed >= ELAPSED_FLOOR_SECONDS, (
        f"取消までの所要時間 {elapsed}秒に、相談作成中の待ち時間"
        f"（{WAIT_SECONDS}秒）が含まれていません")


class _FakeAIResponse:
    status_code = 200
    headers = {"content-type": "application/json"}

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def read(self):
        return b""

    def json(self):
        return {"choices": [{"message": {
            "role": "assistant", "content": "回答本文"}}]}


def _install_fake_ai(monkeypatch):
    class FakeClient:
        def __init__(self, *args, **kwargs):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

        def stream(self, method, url, json=None, headers=None, **kwargs):
            return _FakeAIResponse()

        def post(self, url, json=None, headers=None, **kwargs):
            return _FakeAIResponse()

        def close(self):
            pass

    monkeypatch.setattr(httpx, "Client", FakeClient)


def test_completed_elapsed_includes_creation_wait(
        client, db, monkeypatch):
    _patch_fetchers(monkeypatch, WAIT_SECONDS)
    _install_fake_ai(monkeypatch)
    skill_id, connection_id = _seed_prereqs(db)

    _pressed_ms, cid = _start_consultation(client, skill_id, connection_id)

    # 生成は即応答するフェイク。確定していなければ少し待って読み直す。
    body = None
    for _ in range(100):
        r = client.get(f"{CONSULT_URL}/{cid}")
        assert r.status_code == 200, r.text
        body = r.json()
        if body["status"] in ("succeeded", "failed"):
            break
        time.sleep(0.05)
    assert body["status"] == "succeeded", json.dumps(body, ensure_ascii=False)
    elapsed = body["elapsed_seconds"]
    assert elapsed is not None and elapsed >= ELAPSED_FLOOR_SECONDS, (
        f"完了までの所要時間 {elapsed}秒に、相談作成中の待ち時間"
        f"（{WAIT_SECONDS}秒）が含まれていません")
