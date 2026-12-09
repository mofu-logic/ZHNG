"""銘柄詳細画面の相談履歴からの相談削除（2026-12-09 ろじさん決定）。

仕様:
1. 銘柄詳細画面（/stocks/{code}）の「AI相談」節の相談履歴表で、
   各行の右端の操作カラムに、「回答を見る」の隣に「削除」操作が
   並ぶ。対象は完了（succeeded）・失敗（failed）の行。
2. 「回答作成中」（status=running）の行には削除操作が使えない
   （ボタン無効または非表示）。
3. サーバ側でも状態を検証する: 既存の削除 API
   DELETE /api/v1/ai-consultations/{id} は running の相談の削除を
   拒否し、理由（detail）付きのエラー応答を返す。存在しない相談は
   従来どおり 404。
4. succeeded / failed の相談は既存 API で削除でき、削除後は履歴
   （行フラグメント GET /stocks/{code}/ai-consultations/rows）に
   その行が現れない。
5. 削除は状態を変える操作としてログに記録される（既存の
   ai_consultation.deleted イベントが削除時に出ること。回答本文や
   文脈はログに含めない）。
6. 詳細画面の行フラグメント（ai_consult_history.html の描画結果）
   に、succeeded / failed の行には削除操作が含まれ、running の
   行には使える形で含まれない。

相談レコードは DB へ直接投入して状態を固定する（実行の非同期や
実時刻・実ネットワークには依存しない）。削除操作の有無は
フラグメント／画面の HTML から、行（スキル名マーカーで特定）を
単位に判定する。

Red の確認（想定）: 現行の履歴フラグメントには削除操作が無く、
削除 API は状態を検証しないため、フラグメント系と running の
削除拒否のテストが失敗する想定。succeeded / failed の削除・
404・削除ログは現行でも満たす回帰ガードとして残す。
"""

import json
import re

from conftest import seed_settings, seed_stock_holding

CONSULT_URL = "/api/v1/ai-consultations"
CODE = "9999"

ANSWER_MARKER = "削除テスト回答本文マーカー"
CONTEXT_MARKER = "削除テスト文脈マーカー"


def _insert_consultation(db, status, skill_name, error=None):
    row = db.execute(
        "INSERT INTO ai_consultations(code, skill_name, skill_markdown,"
        " connection_name, model, context, request, answer,"
        " elapsed_seconds, status, error)"
        " VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)"
        " RETURNING id",
        (CODE, skill_name, "スキル本文", "テスト接続", "fake-model-1",
         CONTEXT_MARKER, "要望テキスト", ANSWER_MARKER, 1.5, status,
         error),
    ).fetchone()
    db.commit()
    return row["id"]


def _rows_fragment(client):
    r = client.get(f"/stocks/{CODE}/ai-consultations/rows")
    assert r.status_code == 200, r.text
    return r.text


def _row_for(html, skill_name):
    """スキル名マーカーを含む <tr>...</tr> を返す。"""
    for match in re.finditer(r"<tr>.*?</tr>", html, re.DOTALL):
        if skill_name in match.group(0):
            return match.group(0)
    raise AssertionError(
        f"履歴にスキル名 {skill_name} の行がありません: {html!r}")


def _last_cell(row_html):
    """行の右端の操作カラム（最後の <td>）を返す。"""
    cells = re.findall(r"<td[^>]*>.*?</td>", row_html, re.DOTALL)
    assert cells, f"行にセルがありません: {row_html!r}"
    return cells[-1]


def _delete_is_usable(row_html):
    """行内に「使える形の」削除操作があるか。

    「削除」という文言が、無効化（disabled／hidden）されていない
    ボタンまたはリンクの中に現れる場合に使えると判定する。
    """
    # 判定は操作カラム（最後のセル）に限定する。スキル名自体に「削除」が
    # 含まれる場合に、行全体を対象にするとスキル名と衝突するため。
    cell = _last_cell(row_html)
    idx = cell.find("削除")
    if idx < 0:
        return False
    # 「削除」の直前にある最も近い button / a の開始タグを見る。
    opening = None
    for match in re.finditer(r"<(button|a)\b[^>]*>", cell[:idx]):
        opening = match
    if opening is None:
        return False
    tag = opening.group(0)
    if "disabled" in tag or "hidden" in tag:
        return False
    return True


# ------------------------------------------------------- フラグメント

def test_rows_fragment_succeeded_delete_beside_view_link(client, db):
    seed_stock_holding(db)
    cid = _insert_consultation(db, "succeeded", "削除対象スキル完了")
    row = _row_for(_rows_fragment(client), "削除対象スキル完了")
    cell = _last_cell(row)
    assert "回答を見る" in cell, f"操作カラムに「回答を見る」がありません: {cell!r}"
    assert "削除" in cell, f"操作カラムに「削除」がありません: {cell!r}"
    assert cell.index("回答を見る") < cell.index("削除"), (
        f"「削除」は「回答を見る」の隣（後）に並ぶはずです: {cell!r}")
    assert _delete_is_usable(row), (
        f"完了した相談の削除操作が使える形ではありません: {row!r}")
    # 削除操作はこの相談を対象にしていること（ID への参照を含む）。
    # 判定は操作カラムに限定する（スキル名の「削除」と衝突しないため）。
    idx = cell.index("削除")
    delete_area = cell[max(0, idx - 600):idx]
    assert str(cid) in delete_area, (
        f"削除操作が相談 {cid} を対象にしていません: {row!r}")


def test_rows_fragment_failed_has_usable_delete(client, db):
    seed_stock_holding(db)
    _insert_consultation(
        db, "failed", "削除対象スキル失敗", error="APIがエラーを返しました")
    row = _row_for(_rows_fragment(client), "削除対象スキル失敗")
    cell = _last_cell(row)
    assert "削除" in cell, f"失敗した相談の操作カラムに「削除」がありません: {cell!r}"
    assert _delete_is_usable(row), (
        f"失敗した相談の削除操作が使える形ではありません: {row!r}")


def test_rows_fragment_running_has_no_usable_delete(client, db):
    seed_stock_holding(db)
    _insert_consultation(db, "running", "作成中スキル")
    row = _row_for(_rows_fragment(client), "作成中スキル")
    assert "回答作成中" in row
    assert not _delete_is_usable(row), (
        f"回答作成中の相談に使える削除操作があります: {row!r}")


def test_detail_page_succeeded_row_has_delete_beside_view(client, db):
    seed_stock_holding(db)
    seed_settings(db)
    _insert_consultation(db, "succeeded", "詳細画面スキル完了")
    r = client.get(f"/stocks/{CODE}")
    assert r.status_code == 200, r.status_code
    section = r.text[r.text.index("AI相談"):]
    row = _row_for(section, "詳細画面スキル完了")
    cell = _last_cell(row)
    assert "回答を見る" in cell and "削除" in cell, (
        f"詳細画面の履歴で「回答を見る」の隣に「削除」がありません: {cell!r}")
    assert cell.index("回答を見る") < cell.index("削除")
    assert _delete_is_usable(row)


# ------------------------------------------------------------ 削除 API

def test_delete_api_running_is_rejected_with_detail_and_remains(
        client, db):
    seed_stock_holding(db)
    cid = _insert_consultation(db, "running", "作成中スキルAPI")
    r = client.delete(f"{CONSULT_URL}/{cid}")
    assert r.status_code != 404, r.text
    assert 400 <= r.status_code < 500, (
        f"running の削除はエラーで拒否されるはずです: {r.status_code} {r.text}")
    body = r.json()
    detail = body.get("detail") if isinstance(body, dict) else None
    assert detail, f"拒否の理由（detail）が応答に含まれていません: {r.text}"
    # 削除されていないこと。
    assert client.get(f"{CONSULT_URL}/{cid}").status_code == 200
    row = _row_for(_rows_fragment(client), "作成中スキルAPI")
    assert row  # 履歴にも残っている


def test_delete_api_unknown_id_is_404(client, db):
    seed_stock_holding(db)
    r = client.delete(f"{CONSULT_URL}/999999")
    assert r.status_code == 404, r.text
    body = r.json()
    assert isinstance(body, dict) and body.get("detail"), r.text


def test_delete_api_succeeded_succeeds_and_disappears_from_rows(
        client, db):
    seed_stock_holding(db)
    cid = _insert_consultation(db, "succeeded", "API削除スキル完了")
    r = client.delete(f"{CONSULT_URL}/{cid}")
    assert r.status_code in (200, 204), r.text
    assert client.get(f"{CONSULT_URL}/{cid}").status_code == 404
    fragment = _rows_fragment(client)
    assert "API削除スキル完了" not in fragment, (
        "削除した相談が履歴フラグメントに残っています")


def test_delete_api_failed_succeeds_and_disappears_from_rows(client, db):
    seed_stock_holding(db)
    cid = _insert_consultation(
        db, "failed", "API削除スキル失敗", error="失敗理由テキスト")
    r = client.delete(f"{CONSULT_URL}/{cid}")
    assert r.status_code in (200, 204), r.text
    assert client.get(f"{CONSULT_URL}/{cid}").status_code == 404
    fragment = _rows_fragment(client)
    assert "API削除スキル失敗" not in fragment, (
        "削除した相談が履歴フラグメントに残っています")


# ------------------------------------------------------------ 削除ログ

def test_delete_logs_deleted_event_without_answer_or_context(client, db):
    seed_stock_holding(db)
    cid = _insert_consultation(db, "succeeded", "ログ確認スキル")
    r = client.delete(f"{CONSULT_URL}/{cid}")
    assert r.status_code in (200, 204), r.text
    rows = db.execute(
        "SELECT * FROM app_logs WHERE body = %s",
        ("ai_consultation.deleted",),
    ).fetchall()
    assert rows, "削除時に ai_consultation.deleted イベントが記録されていません"
    dump = json.dumps(
        [{"body": row["body"], "attributes": row["attributes"]}
         for row in rows],
        ensure_ascii=False, default=str)
    assert ANSWER_MARKER not in dump, "削除ログに回答本文が含まれています"
    assert CONTEXT_MARKER not in dump, "削除ログに文脈が含まれています"
