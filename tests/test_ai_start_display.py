"""AI相談の開始時表示（2026-12-19、ろじさん決定）。

仕様:
- 「AIに相談」を押した直後に「開始しました」旨のダイアログを表示する
  （明示的に知らせるためダイアログは残す）。サーバ応答（文脈組み立てで
  10数秒かかる）を待ってから出さない。
- 押した直後に相談履歴表の先頭へ仮の行を足し、既存の実行中表示の形
  （スピナー＋状態文言＋経過カウント）で「データ準備中」と出す。
  経過の起点は押した時点。
- サーバ応答が返って相談が始まったら、仮の行を本物の行（状態文言は
  既存の「回答作成中」）に差し替え、経過の起点は押した時点のまま
  連続させる（部分更新で起点が後ろへ戻らない）。
- 開始に失敗したら仮の行を取り除き、既存のエラー表示
  （#ai-consult-error）で知らせる。通信自体が失敗した場合も同様。
- 履歴が空（「相談履歴はまだありません。」）の状態からでも仮の行を
  表として出し、失敗時は空の表示へ戻す。
- 仮の行のスキル名・モデル名は、選択中のスキル・モデル接続のもの。
  選択肢の表示文言（説明付き）から切り取るのではなく、値として持つ。

振る舞いの実測は tests_e2e/test_ai_start_display.py が担い、本ファイルは
描画された画面の契約（文言・部品の形・処理の順序・差し替えの手がかり）を
固定する。

Red の確認（想定）: 現行はサーバ応答後にダイアログを出し、仮の行が
無いため、文言・順序・data 属性のアサーションで失敗する。
セットアップ由来のエラーでは失敗しないこと。
"""

from pathlib import Path

from conftest import seed_settings, seed_stock_holding

CODE = "9999"
REPO_ROOT = Path(__file__).resolve().parent.parent


def _seed_ai_section(db):
    seed_stock_holding(db, code=CODE)
    seed_settings(db)
    db.execute(
        "INSERT INTO ai_connections(name, endpoint, model)"
        " VALUES ('テスト接続', 'https://ai.example.test/v1', 'm1')")
    db.execute(
        "INSERT INTO ai_skills(markdown) VALUES (%s)",
        ("---\nname: テストスキル\ndescription: 説明文\n---\n\n本文\n",))
    db.commit()


def _detail_page(client, db):
    _seed_ai_section(db)
    r = client.get(f"/stocks/{CODE}")
    assert r.status_code == 200, r.text
    return r.text


def _submit_handler(page):
    """AI相談フォームの submit ハンドラ部分を取り出す。"""
    start = page.index("document.getElementById('ai-consult-form')")
    end = page.index("data-cancel-consultation", start)
    return page[start:end]


def test_start_dialog_and_provisional_row_before_server_response(client, db):
    page = _detail_page(client, db)
    handler = _submit_handler(page)

    # 開始を知らせるダイアログと仮の行の状態文言
    assert "開始しました" in handler
    assert "データ準備中" in page

    # ダイアログ表示と仮の行の追加は、開始リクエスト（fetch）より前。
    # サーバ応答を待ってから出す形に戻っていないこと。
    fetch_at = handler.index("fetch('/api/v1/ai-consultations'")
    assert handler.index("開始しました") < fetch_at, (
        "開始ダイアログがサーバ応答後に出る形になっています")
    assert handler.index("addProvisionalHistoryRow") < fetch_at, (
        "仮の行がサーバ応答後に足される形になっています")

    # 仮の行は既存の実行中表示の部品の形（running-status＋spinner＋
    # elapsed-clock＋data-elapsed-start）で出す。新部品を作らない。
    for marker in ("running-status", "spinner", "elapsed-clock",
                   "data-elapsed-start"):
        assert marker in page, f"実行中表示の部品 {marker} がありません"


def test_provisional_row_uses_selected_skill_and_model_values(client, db):
    page = _detail_page(client, db)
    # 説明付きの表示文言から切り取らず、値として持つ
    assert 'data-skill-name="テストスキル"' in page
    assert 'data-model="m1"' in page


def test_failure_removes_provisional_row_and_shows_existing_error(client, db):
    page = _detail_page(client, db)
    handler = _submit_handler(page)
    # 失敗（応答エラー・通信失敗の両方）で仮の行を取り除く
    assert handler.count("removeProvisionalHistoryRow") >= 2, (
        "開始失敗時に仮の行を取り除く経路が不足しています")
    # 既存のエラー表示で知らせる（通信失敗でも無言で終わらない）
    assert "ai-consult-error" in handler
    assert "相談を開始できませんでした" in handler


def test_elapsed_origin_applied_via_running_row_consultation_id(client, db):
    """差し替え後の本物の行は停止ボタンの相談IDで特定し起点を保つ。"""
    page = _detail_page(client, db)
    assert "applyElapsedOrigins" in page
    assert "data-cancel-consultation" in page
    _seed = db.execute(
        "INSERT INTO ai_consultations(code, skill_name, skill_markdown,"
        " connection_name, model, context, request, status)"
        " VALUES (%s, 'テストスキル', '本文', 'テスト接続', 'm1',"
        " '文脈', '要望', 'running') RETURNING id",
        (CODE,)).fetchone()
    db.commit()
    r = client.get(f"/stocks/{CODE}/ai-consultations/rows")
    assert r.status_code == 200, r.text
    assert f'data-cancel-consultation="{_seed["id"]}"' in r.text
    assert "回答作成中" in r.text


def test_screen_specs_describe_start_display():
    for rel in ("docs/domain/ai-consultation.md",
                "docs/screens/ai-consultation.md"):
        text = (REPO_ROOT / rel).read_text(encoding="utf-8")
        assert "データ準備中" in text, f"{rel} に開始時表示の記述がありません"
