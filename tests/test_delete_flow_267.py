"""Issue #267 PR-2: 株式イベントの削除を設定対象に含める＋
削除の確認フローの共通部品化（判断3）.

仕様（期待する振る舞い）:

- base.html の共通スクリプトに, 削除・取消フローの骨格
  runDeleteFlow({enabled, confirm, action, resultTitle,
  resultMessage}) を置く:
  - enabled が真のときだけ confirm() を実行し, false が返れば
    中断する（confirm の中で影響プレビューの取得と表示を
    行ってよい）.
  - action() を実行する. action が false を返したら（自身で
    失敗を報告済みの場合）結果ダイアログは出さない. action が
    例外を投げたら（apiJson がダイアログ表示済みで投げる場合）
    も結果ダイアログは出さない.
  - 成功したら resultTitle／resultMessage（関数なら action の
    戻り値を渡して文言を作る）で結果ダイアログ（showDialog）
    を出す.
- 次の5つの操作が runDeleteFlow に乗る: 取引履歴の注文の取消,
  取引履歴の履歴の削除, 株式イベントの削除, 購入候補の削除,
  証券会社の削除.
- 株式イベントの削除は設定 confirm_dialogs_enabled を参照する:
  オフのときはプレビューも確認も出さず即座に削除して結果
  ダイアログだけを出す. オンのときは現行どおりプレビュー付き
  確認ダイアログを出す（プレビューの内容・文言, 結果ダイアログ
  の文言は現行のまま）.
- 設定画面の「削除・取消の前に確認ダイアログを表示する」の
  説明文に対象として「株式イベントの削除」が含まれる.
- DESIGN.md 第6節の部品目録に, 削除・取消のフローの型が
  定義される（骨格は runDeleteFlow に集約し, 新しい削除・取消は
  この流れに乗せる旨）.

変えないもの（ガードとして固定する）: 各操作の影響プレビューの
取得（delete-preview）, 結果ダイアログの文言.

流儀は tests/test_dialog_shell_259.py（テンプレート実物の静的
照合, アンカーで範囲を切り分ける）と
tests/test_confirm_dialogs_setting.py（描画確認）に合わせる.

Playwright e2e は見送った: tests_e2e/ のシードには株式イベント
（holding_events）の行が無く, 設定オフでの削除を通すには
holding_events への直接投入と設定値の差し替えを e2e 基盤側に
足す必要があり, 無理なく書ける範囲を超えるため. 振る舞いの
固定は本ファイルの静的照合＋描画確認で行う（経緯は結果ファイル
~/stock-app-work/ux-fix-267-results.md に記録）.
"""
import re
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent
TEMPLATES_DIR = REPO_ROOT / "web" / "app" / "templates"
DESIGN_MD = REPO_ROOT / "DESIGN.md"


def _template(name):
    return (TEMPLATES_DIR / name).read_text(encoding="utf-8")


def _region(text, start_marker, end_marker=None):
    """アンカーでコード範囲を切り分ける（259 の流儀）."""
    start = text.find(start_marker)
    assert start != -1, (
        f"範囲の起点 {start_marker!r} が見つかりません"
        "（ハンドラのコード範囲を特定できません）"
    )
    if end_marker is None:
        return text[start:]
    end = text.find(end_marker, start + len(start_marker))
    assert end != -1, (
        f"範囲の終点 {end_marker!r} が見つかりません"
        "（ハンドラのコード範囲を特定できません）"
    )
    return text[start:end]


# ------------------------------------------------- ハンドラの範囲

def _cancel_region(text):
    # 取引履歴の注文の取消: [data-cancel] から履歴の削除まで.
    return _region(
        text,
        "closest('[data-cancel]')",
        "closest('[data-del]')",
    )


def _history_delete_region(text):
    # 取引履歴の履歴の削除: [data-del] から約定追加の節まで.
    return _region(
        text,
        "closest('[data-del]')",
        "// Execution additions",
    )


def _stock_event_delete_region(text):
    # 株式イベントの削除: 節の冒頭（無効化ヘルパーを含む）から,
    # プレビュー表示と削除実行（stock-event-delete-apply）までを
    # 1つの範囲とする. この範囲が削除フロー全体である.
    # #262 単位Gでボタンの配線は委譲形（closest）になったため,
    # 範囲の起点は節の見出しコメントに置く.
    return _region(text, "// Stock event deletion follows")


def _candidate_delete_region(text):
    return _region(text, "closest('[data-del-candidate]')")


def _broker_delete_region(text):
    return _region(text, "querySelectorAll('[data-del-broker]')")


HANDLERS = [
    ("orders.html", _cancel_region, "取引履歴の注文の取消"),
    ("orders.html", _history_delete_region, "取引履歴の履歴の削除"),
    ("orders.html", _stock_event_delete_region, "株式イベントの削除"),
    ("candidates.html", _candidate_delete_region, "購入候補の削除"),
    ("settings.html", _broker_delete_region, "証券会社の削除"),
]


# ------------------------------------------- base.html の骨格

def _flow_region():
    """base.html の runDeleteFlow の定義域."""
    base = _template("base.html")
    m = re.search(
        r"(?:async\s+)?function\s+runDeleteFlow|runDeleteFlow\s*=",
        base,
    )
    assert m, (
        "base.html の共通スクリプトに runDeleteFlow の定義が"
        "ありません（削除・取消フローの骨格が集約されていません）"
    )
    start = m.start()
    ends = [
        pos
        for marker in (
            "\n  // Form dialog shell",
            "\n  // Hover tooltip",
            "\n  // Policy checkboxes",
        )
        if (pos := base.find(marker, start + 1)) != -1
    ]
    end = min(ends) if ends else start + 6000
    return base[start:end]


def test_base_defines_run_delete_flow():
    region = _flow_region()
    header = region[:400]
    for param in ("enabled", "confirm", "action",
                  "resultTitle", "resultMessage"):
        assert param in header, (
            f"runDeleteFlow の引数に {param} がありません"
            "（runDeleteFlow({{enabled, confirm, action, "
            "resultTitle, resultMessage}}) の形であること）"
        )


def test_flow_confirm_runs_only_when_enabled():
    region = _flow_region()
    gate = re.search(r"if\s*\(\s*enabled\s*\)", region)
    assert gate, (
        "runDeleteFlow に enabled のときだけ confirm を実行する"
        "設定ゲート（if (enabled)）がありません"
    )
    confirm_call = re.search(r"await\s+confirm\w*\s*\(", region)
    assert confirm_call, "runDeleteFlow が confirm() を呼んでいません"
    assert gate.start() < confirm_call.start(), (
        "confirm() が enabled のゲートより前に実行されています"
    )


def test_flow_aborts_when_confirm_returns_false():
    region = _flow_region()
    # confirm の戻り値を見て, false なら中断する形であること.
    assert re.search(r"!\s*\w*[Oo]k\b|===\s*false|==\s*false", region), (
        "runDeleteFlow が confirm の false 戻りで中断する形に"
        "なっていません"
    )


def test_flow_runs_action():
    region = _flow_region()
    assert re.search(r"await\s+action\s*\(|action\s*\(\s*\)", region), (
        "runDeleteFlow が action() を実行していません"
    )


def test_flow_false_action_result_suppresses_result_dialog():
    region = _flow_region()
    assert re.search(r"===\s*false|==\s*false", region), (
        "runDeleteFlow に action の false 戻りで結果ダイアログを"
        "出さない判定（=== false）がありません"
    )
    assert region.find("false") < region.rfind("showDialog"), (
        "false 戻りの判定が結果ダイアログ（showDialog）より"
        "前にありません"
    )


def test_flow_exception_suppresses_result_dialog():
    region = _flow_region()
    assert "try" in region and "catch" in region, (
        "runDeleteFlow に action の例外で結果ダイアログを出さない"
        "ための try/catch がありません"
    )


def test_flow_success_shows_result_dialog():
    region = _flow_region()
    assert "showDialog" in region, (
        "runDeleteFlow が成功時に結果ダイアログ（showDialog）を"
        "出していません"
    )
    assert "resultTitle" in region and "resultMessage" in region, (
        "結果ダイアログの文言が resultTitle／resultMessage から"
        "作られていません"
    )
    action_at = re.search(r"await\s+action\s*\(|action\s*\(\s*\)", region)
    assert action_at and action_at.start() < region.rfind("showDialog"), (
        "結果ダイアログが action の実行より前に出ています"
    )
    # resultMessage（や resultTitle）が関数なら action の戻り値を
    # 渡して文言を作る形であること.
    assert "typeof" in region, (
        "runDeleteFlow に resultMessage／resultTitle が関数の"
        "場合の分岐（typeof チェック）がありません"
    )


# --------------------------------- 5つの操作が骨格に乗ること

@pytest.mark.parametrize(
    "template_name,region_fn,label",
    HANDLERS,
    ids=[h[2] for h in HANDLERS],
)
def test_handler_uses_run_delete_flow(template_name, region_fn, label):
    region = region_fn(_template(template_name))
    assert "runDeleteFlow" in region, (
        f"{label}（{template_name}）のハンドラが共通骨格 "
        "runDeleteFlow を使っていません"
    )


# --------------------------- 株式イベントの削除と設定の連動

def test_stock_event_delete_consults_confirm_flag():
    region = _stock_event_delete_region(_template("orders.html"))
    assert "CONFIRM_DIALOGS_ENABLED" in region, (
        "株式イベントの削除が設定 CONFIRM_DIALOGS_ENABLED を"
        "参照していません（現行は設定を見ず常にプレビュー付き"
        "確認ダイアログを出しています）"
    )


def test_rendered_stock_event_delete_consults_confirm_flag(client, db):
    from conftest import seed_settings, seed_stock_holding

    seed_settings(db)
    seed_stock_holding(db)
    region = _stock_event_delete_region(client.get("/orders-and-stock-events").text)
    assert "CONFIRM_DIALOGS_ENABLED" in region
    assert "runDeleteFlow" in region


# --------------------------------------- 設定画面の説明文

def _settings_note_from(text):
    """設定画面の確認ダイアログの説明文（.note）の範囲."""
    start = text.find('name="confirm_dialogs_enabled"')
    assert start != -1, "設定画面に confirm_dialogs_enabled がありません"
    return _region(text[start:], '<div class="note">', "</div>")


def test_settings_note_lists_stock_event_delete():
    note = _settings_note_from(_template("settings.html"))
    assert "株式イベントの削除" in note, (
        "設定画面の「削除・取消の前に確認ダイアログを表示する」の"
        "説明文に対象として「株式イベントの削除」が含まれていません"
        "（対象の列挙と実装が一致していません）"
    )


def test_rendered_settings_note_lists_stock_event_delete(client, db):
    page = client.get("/settings").text
    note = _settings_note_from(page)
    assert "株式イベントの削除" in note


# ------------------------------------------- DESIGN.md の目録

def _design_delete_flow_entry():
    design = DESIGN_MD.read_text(encoding="utf-8")
    m = re.search(r"\*\*削除・取消[^\n]*\*\*", design)
    assert m, (
        "DESIGN.md 第6節の部品目録に「削除・取消」のフローの型が"
        "定義されていません"
    )
    return design[m.start():m.start() + 700]


def test_design_catalog_defines_delete_flow():
    entry = _design_delete_flow_entry()
    assert "runDeleteFlow" in entry, (
        "目録の定義に骨格 runDeleteFlow への集約が書かれていません"
    )
    assert "base.html" in entry, (
        "目録の定義に骨格の置き場所（base.html の共通スクリプト）"
        "が書かれていません"
    )


def test_design_catalog_says_new_deletes_use_flow():
    entry = _design_delete_flow_entry()
    assert "乗せ" in entry or "この流れ" in entry, (
        "目録の定義に, 新しい削除・取消はこの流れに乗せる旨が"
        "書かれていません"
    )


# ------------------------- 変えないもの（ガード: 現行で合格）

def test_stock_event_delete_keeps_preview_fetch():
    # オン時のプレビュー付き確認は現行どおり: 削除前に
    # delete-preview を取得する.
    region = _stock_event_delete_region(_template("orders.html"))
    assert "delete-preview" in region


@pytest.mark.parametrize(
    "template_name,region_fn,label,wording",
    [
        ("orders.html", _cancel_region, "注文の取消", "を取り消しました。"),
        ("orders.html", _history_delete_region, "注文の削除", "を削除しました。"),
        ("orders.html", _stock_event_delete_region, "株式イベントの削除", "を削除しました。"),
        ("candidates.html", _candidate_delete_region, "購入候補の削除", "を削除しました。"),
        ("settings.html", _broker_delete_region, "証券会社の削除", "を削除しました。"),
    ],
    ids=["注文の取消", "注文の削除", "株式イベントの削除",
         "購入候補の削除", "証券会社の削除"],
)
def test_handler_keeps_result_wording(template_name, region_fn, label, wording):
    region = region_fn(_template(template_name))
    assert wording in region, (
        f"{label}の結果ダイアログの文言（{wording}）が"
        "変わっています（文言は現行のままであること）"
    )


# ----------------- PR-2 レビュー要対応の回帰防止（修正担当で追加）

def test_stock_event_delete_blocks_reentry_while_busy():
    # 要対応1: プレビュー取得中・表示中に別の削除ボタンが押せると,
    # 開いている確認の対象が後から押された行に差し替わり, 古い方の
    # 行が削除される. 処理中は再入を止めるガードと, 対象ボタンの
    # 無効化が要る（履歴の削除フローの処理中ガード相当）.
    region = _stock_event_delete_region(_template("orders.html"))
    guard = re.search(r"if\s*\(\s*stockEventDeleteBusy\s*\)\s*return\s*;", region)
    assert guard, (
        "株式イベント削除のクリックハンドラに, 処理中の再入を"
        "止めるガード（stockEventDeleteBusy のチェック）がありません"
    )
    set_busy = region.find("stockEventDeleteBusy = true")
    assert set_busy != -1, "処理中フラグを立てる処理がありません"
    assert guard.start() < set_busy, (
        "再入ガードが処理中フラグを立てる処理より前にありません"
    )
    preview_at = region.find("/delete-preview")
    assert set_busy < preview_at, (
        "処理中フラグがプレビュー取得より後に立っています"
        "（取得中の二重クリックで対象が差し替わります）"
    )
    assert ".disabled = true" in region, (
        "処理中に株式イベントの削除ボタンを無効化していません"
    )
    assert "stockEventDeleteBusy = false" in region[set_busy:], (
        "中断・失敗時に処理中フラグを戻す処理がありません"
        "（ボタンが押せなくなったままになります）"
    )
    assert ".disabled = false" in region, (
        "中断・失敗時にボタンの無効化を戻す処理がありません"
    )


def test_stock_event_delete_result_message_omits_stock_name():
    # 要対応2: 結果ダイアログの文言に銘柄名（stocks.name 由来,
    # ボタンの data-name）を連結すると, HTML を含む銘柄名で表示が
    # 崩れる. 文言は銘柄コードと種別だけで組み立てること.
    region = _stock_event_delete_region(_template("orders.html"))
    assert "dataset.name" not in region, (
        "株式イベント削除の結果文言に銘柄名（dataset.name）が"
        "使われています（HTML を含む銘柄名が混ざります）"
    )
    assert "stockEventDeleteBtn.dataset.kindLabel" in region, (
        "結果文言から種別（kindLabel）が無くなっています"
    )
    assert "stockEventDeleteBtn.dataset.code" in region, (
        "結果文言から銘柄コードが無くなっています"
    )
