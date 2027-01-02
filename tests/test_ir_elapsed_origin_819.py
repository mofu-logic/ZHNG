"""Issue #819: 保有株のニュースの経過表示を押した時点起点にする。

仕様（AI相談と同じ考え方、型は DESIGN.md「実行中表示」）:
- 「保有株のニュースを取得する」を押した時点を経過の起点とし、
  サーバ応答・再読み込みを待たずその場で実行中表示を出す。
- 開始成功後は再読み込みせず実行中表示を続け、進捗をポーリングで
  更新する。起点は押した時点のまま連続させる。
- 開始失敗（応答エラー・通信失敗）では実行中表示を取り除き、
  既存のエラー表示で知らせ、ボタンとAI選択を戻す。
- 完了したら再読み込みせずボタンとAI選択を戻す（#832）。
  結果はサマリー画面に表示される（取得操作はデータ更新画面、
  #1035）。再読み込み・別タブで開いた実行中表示はサーバの
  開始時刻が起点（現行どおり）。

振る舞いの実測は tests_e2e/test_ir_elapsed_origin_819.py が担い、
本ファイルは描画された画面の契約（処理の順序・部品の形）を固定する。
"""
from pathlib import Path

from conftest import seed_settings

REPO_ROOT = Path(__file__).resolve().parent.parent


def _data_page(client, db):
    seed_settings(db)
    r = client.get("/data")
    assert r.status_code == 200, r.text
    return r.text


def _ir_script(page):
    start = page.index("const irBtn")
    end = page.index("</script>", start)
    return page[start:end]


def test_running_status_shown_at_press_before_response(client, db):
    script = _ir_script(_data_page(client, db))
    handler = script[script.index("irBtn.addEventListener"):]
    # 押した時点を起点に、その場で実行中表示を出してから開始を送る
    assert "Date.now()" in handler
    assert handler.index("showIrRunning") < handler.index(
        "fetch('/api/v1/ir-checks'")
    # 実行中表示は既存の型（running-status＋spinner＋elapsed-clock＋
    # data-elapsed-start）で出す。新部品を作らない。
    for marker in ("running-status", "spinner", "elapsed-clock",
                   "elapsedStart"):
        assert marker in script, marker
    assert "保有株のニュースを取得中です" in script


def test_success_keeps_display_and_polls_without_reload(client, db):
    script = _ir_script(_data_page(client, db))
    handler = script[script.index("irBtn.addEventListener"):]
    # 成功後は再読み込みせずポーリングへ移り、完了時も再読み込み
    # せずボタンとAI選択を戻す（#832）。結果節はサマリーにある
    # ため、この画面では差し替えない（#1035）。
    assert "pollIrCheck()" in handler
    assert "location.reload()" not in handler
    poll = script[script.index("async function pollIrCheck"):]
    poll = poll[:poll.index("irBtn.addEventListener")]
    assert "location.reload()" not in poll
    assert "refreshPageRegions(['ir-check-results'])" not in poll
    assert "irBtn.disabled = false" in poll
    assert "irConnection.disabled = false" in poll
    # 進捗はポーリングで更新する
    assert "ir-check-progress" in poll


def test_failure_removes_running_status_and_shows_error(client, db):
    script = _ir_script(_data_page(client, db))
    handler = script[script.index("irBtn.addEventListener"):]
    # 応答エラー・通信失敗の両方で実行中表示を取り除く
    assert handler.count("hideIrRunning") >= 2
    assert "irError.textContent" in handler


def test_screen_spec_describes_press_origin():
    text = (REPO_ROOT / "docs/screens/data-update.md").read_text(
        encoding="utf-8")
    assert "押した時点" in text
