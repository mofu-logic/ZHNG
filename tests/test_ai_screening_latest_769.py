"""Issue #769: AIスクリーニングの点数と理由を直近の1回だけ保存する。

固定する振る舞い（仕様の正典は Issue #769）：

- 完了した実行の点数・理由は、メモリ上の実行が消えても
  （再読み込み・別タブ・サーバ再起動相当）既存の点数・理由列に
  復元され、進捗文言も既存の形で出る。点数ソートも効く。
- 次回実行の開始で前回分は置き換わる（直近の1回だけ）。
  開始前の検証失敗では前回分を消さない。
- 停止・銘柄ごとの失敗・全体失敗でも、完了済み分は残る。
- サーバ再起動で中断された実行は起動時に失敗として確定し、
  完了済み分は残る（保有株のニュースと同じ形）。
- フィルタ変更・母集団からの離脱／復帰でも、点数・理由は
  銘柄コードで紐づく。対象でない銘柄は空欄でソート末尾。
"""
import re

import pytest

PAGE = "/ai-screening"
ROWS = "/ai-screening/rows"
RUNS = "/api/v1/ai-screening-runs"


@pytest.fixture(autouse=True)
def _clear_runs():
    from app.core import ai_screening

    ai_screening._RUNS.clear()
    yield
    ai_screening._RUNS.clear()


def _seed(db):
    for code, name, held, candidate in (
            ("1111", "アルファ食品", True, False),
            ("2222", "ベータ銀行", False, True),
            ("3333", "ガンマ食品", True, True)):
        db.execute(
            "INSERT INTO stocks(code, name, market, industry)"
            " VALUES (%s, %s, %s, %s)", (code, name, "東証", "食料品"))
        if held:
            db.execute(
                "INSERT INTO holdings(code, account_type, broker,"
                " avg_price, shares) VALUES (%s, %s, %s, 900, 100)",
                (code, "特定", "A証券"))
        if candidate:
            db.execute(
                "INSERT INTO candidates(code) VALUES (%s)", (code,))
    row = db.execute(
        "INSERT INTO ai_connections(name, endpoint, api_key, model)"
        " VALUES (%s, %s, %s, %s) RETURNING id",
        ("テスト接続", "https://ai.example.test/v1",
         "test-only-key", "fake-model")).fetchone()
    db.commit()
    return row["id"]


def _fake_chat(monkeypatch, scores, fail_codes=()):
    from app.core import ai_screening

    def fake_post_chat(connection, messages, **kwargs):
        code = re.search(
            r"銘柄コード: (\d{4})", messages[-1]["content"]).group(1)
        if code in fail_codes:
            raise RuntimeError("接続できませんでした")
        return {"choices": [{"message": {"content": (
            f"点数：{scores[code]}\n理由：{code} の評価理由です。"
            "尺度は100点満点です。")}}]}

    monkeypatch.setattr(ai_screening, "_post_chat", fake_post_chat)


def _run_api(client, connection_id, codes):
    r = client.post(RUNS, json={
        "codes": codes, "connection_id": connection_id,
        "request": "評価してください"})
    assert r.status_code == 201, r.text
    return r.json()["id"]


def _forget_memory():
    """サーバ再起動・別プロセス相当に、メモリ上の実行を消す。"""
    from app.core import ai_screening

    ai_screening._RUNS.clear()


def _codes(fragment):
    return re.findall(r"data-code=\"(\d{4})\"", fragment)


def test_completed_run_survives_memory_loss_and_sort_works(
        client, db, monkeypatch):
    connection_id = _seed(db)
    _fake_chat(monkeypatch, {"1111": 80, "2222": 65})
    run_id = _run_api(client, connection_id, ["1111", "2222"])
    _forget_memory()

    # 実行の取得も保存済みの直近1回から返る
    run = client.get(f"{RUNS}/{run_id}").json()
    assert run["status"] == "succeeded"
    items = {item["code"]: item for item in run["items"]}
    assert items["1111"]["score"] == 80
    assert "1111 の評価理由" in items["1111"]["reason"]

    # 再読み込み相当の画面に点数・理由と進捗文言が戻る
    html = client.get(PAGE).text
    assert ">80<" in html and ">65<" in html
    assert "1111 の評価理由" in html
    assert "2／2銘柄 完了（完了しました）" in html
    # ヘルプ文言も実態（直近1回だけ保存）に合う
    assert "結果は保存されません" not in html
    assert "直近の1回" in html
    # 実行ボタンは有効に戻り、停止ボタンは出ない
    run_btn = re.search(
        r"<button[^>]*id=\"screening-run\"[^>]*>", html).group(0)
    assert "disabled" not in run_btn
    assert "id=\"screening-stop\" style=\"display:none\"" in html

    # run_id 無しの行フラグメントでも点数ソートが効く
    # （対象でない 3333 は末尾）
    fragment = client.get(
        ROWS, params={"sort": "score", "dir": "desc"}).text
    assert _codes(fragment) == ["1111", "2222", "3333"]
    assert ">80<" in fragment

    # 保存済みソート（Cookie）でも初期描画が点数順になる
    client.cookies.set("sort_ai-screening-table", "score:asc")
    html = client.get(PAGE).text
    assert _codes(html) == ["2222", "1111", "3333"]


def test_next_run_replaces_previous_and_validation_keeps_it(
        client, db, monkeypatch):
    connection_id = _seed(db)
    _fake_chat(monkeypatch, {"1111": 80, "2222": 65, "3333": 40})
    _run_api(client, connection_id, ["1111", "2222"])

    # 開始前の検証失敗では前回分を消さない
    r = client.post(RUNS, json={
        "codes": [], "connection_id": connection_id,
        "request": "評価してください"})
    assert r.status_code == 422
    _forget_memory()
    html = client.get(PAGE).text
    assert "1111 の評価理由" in html

    # 次回実行で前回分は置き換わる（対象外になった銘柄は空欄）
    _run_api(client, connection_id, ["3333"])
    _forget_memory()
    html = client.get(PAGE).text
    assert "3333 の評価理由" in html
    assert "1111 の評価理由" not in html
    assert "2222 の評価理由" not in html
    assert "1／1銘柄 完了（完了しました）" in html


def test_cancelled_and_item_failure_results_persist(
        client, db, monkeypatch):
    from app.core import ai_screening
    from app.core.ai_chat_client import ConsultationCancelled

    connection_id = _seed(db)
    # 銘柄ごとの失敗理由も保存される
    _fake_chat(monkeypatch, {"2222": 50}, fail_codes=("1111",))
    _run_api(client, connection_id, ["1111", "2222"])
    _forget_memory()
    html = client.get(PAGE).text
    assert "接続できませんでした" in html
    assert ">50<" in html

    # 停止した実行は、完了済み分だけ残って停止として表示される
    run = ai_screening.start_run(
        ["1111", "2222", "3333"], connection_id, "評価してください")

    def evaluate(code, is_cancelled):
        if code == "2222":
            ai_screening.cancel_run(run["id"])
            raise ConsultationCancelled("取り消されました")
        return 70.0, "停止前の理由です"

    ai_screening.execute_run(run["id"], evaluate=evaluate)
    _forget_memory()
    html = client.get(PAGE).text
    assert ">70<" in html
    assert "停止前の理由" in html
    assert "1／3銘柄 完了（停止しました）" in html
    # 前回分の失敗理由・点数は置き換わって消えている
    assert "接続できませんでした" not in html
    assert ">50<" not in html


def test_overall_failure_persists_status_and_error(client, db):
    from app.core import ai_screening

    connection_id = _seed(db)
    run = ai_screening.start_run(
        ["1111"], connection_id, "評価してください")
    db.execute("DELETE FROM ai_connections WHERE id = %s",
               (connection_id,))
    db.commit()
    ai_screening.execute_run(run["id"])
    _forget_memory()
    html = client.get(PAGE).text
    assert "0／1銘柄 完了（失敗しました）" in html
    assert "モデル接続が削除されています" in html


def test_restart_interrupted_run_closed_at_startup_keeps_done(
        client, db):
    from app.core import ai_screening
    from app.db import initialize_database

    connection_id = _seed(db)
    run = ai_screening.start_run(
        ["1111", "2222"], connection_id, "評価してください")

    def evaluate(code, is_cancelled):
        if code == "2222":
            # プロセスが落ちた相当（execute_run の例外処理を通らない）
            raise KeyboardInterrupt
        return 88.0, "中断前の理由です"

    with pytest.raises(KeyboardInterrupt):
        ai_screening.execute_run(run["id"], evaluate=evaluate)
    _forget_memory()
    initialize_database(db)
    db.commit()

    html = client.get(PAGE).text
    assert ">88<" in html
    assert "中断前の理由" in html
    assert "1／2銘柄 完了（失敗しました）" in html
    assert "サーバーの再起動により中断されました" in html
    # 実行中扱いにはならず、再実行できる
    run_btn = re.search(
        r"<button[^>]*id=\"screening-run\"[^>]*>", html).group(0)
    assert "disabled" not in run_btn


def test_filter_and_universe_changes_keep_code_linkage(
        client, db, monkeypatch):
    connection_id = _seed(db)
    _fake_chat(monkeypatch, {"1111": 80, "2222": 65})
    _run_api(client, connection_id, ["1111", "2222"])
    _forget_memory()

    # フィルタで絞っても対象銘柄の点数・理由は出る
    fragment = client.get(ROWS, params={"category": "held"}).text
    assert _codes(fragment) == ["1111"]
    assert ">80<" in fragment

    # 母集団から消えた銘柄は行ごと出ない
    db.execute("DELETE FROM candidates WHERE code = %s", ("2222",))
    db.commit()
    html = client.get(PAGE).text
    assert _codes(html) == ["1111", "3333"]
    assert "2222 の評価理由" not in html

    # 次回実行前に戻れば、保存済みの点数・理由も戻る
    db.execute("INSERT INTO candidates(code) VALUES (%s)", ("2222",))
    db.commit()
    html = client.get(PAGE).text
    assert "2222 の評価理由" in html
    assert ">65<" in html


def test_cancel_after_memory_loss_is_conflict_not_missing(
        client, db, monkeypatch):
    connection_id = _seed(db)
    _fake_chat(monkeypatch, {"1111": 80})
    run_id = _run_api(client, connection_id, ["1111"])
    _forget_memory()
    # 保存済みの直近1回と一致する完了済み実行の停止は409
    r = client.post(f"{RUNS}/{run_id}/cancel")
    assert r.status_code == 409
    assert r.json()["detail"]
    # 置き換え済み・存在しない実行は404
    assert client.get(f"{RUNS}/no-such-run").status_code == 404
    assert client.post(f"{RUNS}/no-such-run/cancel").status_code == 404


def test_start_persist_failure_keeps_previous_and_does_not_run(
        client, db, monkeypatch):
    from app.core import ai_screening, ai_screening_store

    connection_id = _seed(db)
    _fake_chat(monkeypatch, {"1111": 80, "2222": 65})
    _run_api(client, connection_id, ["1111"])

    def broken_replace(run):
        raise RuntimeError("DBに書けませんでした")

    monkeypatch.setattr(
        ai_screening_store, "replace_latest_run", broken_replace)
    r = client.post(RUNS, json={
        "codes": ["2222"], "connection_id": connection_id,
        "request": "評価してください"})
    assert r.status_code == 500
    assert "保存できませんでした" in r.json()["detail"]
    # 実行は始まっておらず、前回分が残る
    assert ai_screening.latest_run()["status"] == "succeeded"
    _forget_memory()
    html = client.get(PAGE).text
    assert "1111 の評価理由" in html
    assert "2222 の評価理由" not in html


def test_item_and_finish_save_failure_does_not_stop_run(db, monkeypatch):
    from app.core import ai_screening, ai_screening_store

    connection_id = _seed(db)
    run = ai_screening.start_run(
        ["1111"], connection_id, "評価してください")

    def broken_save(*args):
        raise RuntimeError("DBに書けませんでした")

    monkeypatch.setattr(ai_screening_store, "save_item", broken_save)
    monkeypatch.setattr(ai_screening_store, "save_finish", broken_save)
    ai_screening.execute_run(
        run["id"], evaluate=lambda code, is_cancelled: (55.0, "理由"))
    finished = ai_screening.get_run(run["id"])
    assert finished["status"] == "succeeded"
    assert finished["items"][0]["score"] == 55
