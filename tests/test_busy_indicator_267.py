"""Issue #267 PR-3: 処理中表示の共通部品化（判断7）.

仕様（期待する振る舞い）:

- 送信ボタンの無効化は全操作で必須. 処理中表示は速度に
  かかわらず全操作で統一して出す（「速い処理か」の判断を
  操作ごとに追加しない）. 定型の DOM 操作なので共通部品化
  する（Issue #267 本文の判断7, Issue #260 のコメント
  「判断7：処理中表示の型」が正）.
- base.html の共通スクリプトに withBusy(btn, fn, busyLabel)
  を置く:
  - btn を無効化（disabled = true）し, ラベルを busyLabel
    （省略時は「処理中…」）に差し替える.
  - fn() を await し, その戻り値を返す.
  - finally で無効化とラベルを元に戻す.
- 書き込み操作のハンドラは withBusy を使う（対象一覧は下記）.
  削除・取消は, runDeleteFlow の呼び出しをボタンの withBusy
  で包む形とする.
- DESIGN.md 第6節に処理中表示の型がある: 送信ボタンは処理中
  は無効化しラベルを処理中表示に差し替える, 骨格は base.html
  の withBusy に集約する, 新しい書き込み操作はこの形に乗せる.

対象操作の洗い出し（各テンプレートの fetch／apiJson／フォーム
送信を grep で洗い出した結果）:

- history.html: 売買の追加（買い buy-form／売り sell-form）,
  約定の追加（exec-form）, 株式イベントの追加
  （stock-event-form）, 訂正の適用（correctApply. 訂正の
  プレビュー取得は書き込みではないため対象外）, 削除・取消
  （[data-cancel]／[data-del]／株式イベントの削除）
- dashboard.html: 保有の追加（holding-add-save）, 実績に
  合わせる（holding-align-save）, インポート
  （holding-import-run）, 判断の保存（[data-edit-judgment]
  の PUT）, 保有状態の訂正の適用（cApply. プレビュー取得は
  対象外）
- candidates.html: 候補の登録（candidate-form. 現行の手動の
  無効化＋「取得中…」は withBusy に置き換わり, ラベル
  「取得中…」が busyLabel で渡される形）, 候補の編集の保存
  （[data-edit-candidate] の PUT）, 候補の削除
  （[data-del-candidate]）
- master.html: マスタの追加（master-add-form）, マスタの
  編集の保存（[data-edit-benefit] の PUT）
- benefit_memos.html: 優待メモの編集の保存
  （[data-edit-memo] の PUT）
- settings.html: 設定の保存（settings-form）, 証券会社の
  追加（broker-form）, 証券会社の名称変更
  （[data-rename-broker] の PUT）, 証券会社の削除
  （[data-del-broker]）

対象外:
- data.html の手動取得（進捗表示の型のため）
- ダイアログを開くだけのボタン, 削除の確認ダイアログ内の
  ボタン自体（stock-event-delete-apply 等. 削除の実行は
  行ボタンのハンドラ側で withBusy に包む）
- プレビュー取得のみの送信（history の訂正プレビュー,
  dashboard の訂正プレビュー, candidates のコード確認
  プレビュー）: 書き込みではない
- 読み取り専用の取得（保有イベント履歴の GET, 行の再取得）

流儀は tests/test_delete_flow_267.py（テンプレート実物の
静的照合, アンカーで範囲を切り分ける）と描画確認に合わせる.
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
    """アンカーでコード範囲を切り分ける（259／267 の流儀）."""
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

def _buy_region(text):
    return _region(
        text,
        "getElementById('buy-form')",
        "getElementById('sell-form')",
    )


def _sell_region(text):
    return _region(
        text,
        "getElementById('sell-form')",
        "querySelectorAll('[data-cancel]')",
    )


def _exec_region(text):
    return _region(
        text,
        "getElementById('exec-form')",
        "// Corrections share one dialog",
    )


def _stock_event_add_region(text):
    return _region(
        text,
        "getElementById('stock-event-form')",
        "// Stock event deletion follows",
    )


def _correction_apply_region(text):
    return _region(
        text,
        "correctApply.addEventListener('click'",
        "const mainTabs",
    )


def _cancel_region(text):
    return _region(
        text,
        "querySelectorAll('[data-cancel]')",
        "querySelectorAll('[data-del]')",
    )


def _history_delete_region(text):
    return _region(
        text,
        "querySelectorAll('[data-del]')",
        "// Execution additions",
    )


def _stock_event_delete_region(text):
    return _region(text, "querySelectorAll('[data-stock-event-del]')")


def _holding_add_region(text):
    return _region(
        text,
        "getElementById('holding-add-save')",
        "const alignOverlay",
    )


def _holding_align_region(text):
    return _region(
        text,
        "getElementById('holding-align-save')",
        "const importOverlay",
    )


def _import_region(text):
    return _region(
        text,
        "importRunBtn.addEventListener('click'",
        "const KIND_LABEL",
    )


def _judgment_region(text):
    return _region(text, "closest('[data-edit-judgment]')")


def _baseline_correction_apply_region(text):
    return _region(
        text,
        "cApply.addEventListener('click'",
        "cDlg.append(cTitle, cForm)",
    )


def _candidate_register_region(text):
    return _region(
        text,
        "getElementById('candidate-form')",
        "// Editor dialog for policy",
    )


def _candidate_edit_region(text):
    return _region(
        text,
        "querySelectorAll('[data-edit-candidate]')",
        "querySelectorAll('[data-del-candidate]')",
    )


def _candidate_delete_region(text):
    return _region(text, "querySelectorAll('[data-del-candidate]')")


def _master_add_region(text):
    return _region(
        text,
        "getElementById('master-add-form')",
        "document.addEventListener('click', async (e) => {",
    )


def _master_edit_region(text):
    return _region(text, "closest('[data-edit-benefit]')")


def _memo_edit_region(text):
    return _region(text, "querySelectorAll('[data-edit-memo]')")


def _settings_save_region(text):
    return _region(
        text,
        "getElementById('settings-form')",
        "const taxEl",
    )


def _broker_add_region(text):
    return _region(
        text,
        "getElementById('broker-form')",
        "// Rename dialog",
    )


def _broker_rename_region(text):
    return _region(
        text,
        "querySelectorAll('[data-rename-broker]')",
        "querySelectorAll('[data-del-broker]')",
    )


def _broker_delete_region(text):
    return _region(text, "querySelectorAll('[data-del-broker]')")


# withBusy の使用だけを見るハンドラ（削除・取消と候補登録は
# 専用テストで包み方まで見る）.
HANDLERS = [
    ("history.html", _buy_region, "売買の追加（買い）"),
    ("history.html", _sell_region, "売買の追加（売り）"),
    ("history.html", _exec_region, "約定の追加"),
    ("history.html", _stock_event_add_region, "株式イベントの追加"),
    ("history.html", _correction_apply_region, "訂正の適用"),
    ("dashboard.html", _holding_add_region, "保有の追加"),
    ("dashboard.html", _holding_align_region, "実績に合わせる"),
    ("dashboard.html", _judgment_region, "判断の保存"),
    ("dashboard.html", _baseline_correction_apply_region,
     "保有状態の訂正の適用"),
    ("candidates.html", _candidate_edit_region, "候補の編集の保存"),
    ("master.html", _master_add_region, "マスタの追加"),
    ("master.html", _master_edit_region, "マスタの編集の保存"),
    ("benefit_memos.html", _memo_edit_region, "優待メモの編集の保存"),
    ("settings.html", _settings_save_region, "設定の保存"),
    ("settings.html", _broker_add_region, "証券会社の追加"),
    ("settings.html", _broker_rename_region, "証券会社の名称変更"),
]


@pytest.mark.parametrize(
    "template_name,region_fn,label",
    HANDLERS,
    ids=[h[2] for h in HANDLERS],
)
def test_handler_uses_with_busy(template_name, region_fn, label):
    region = region_fn(_template(template_name))
    assert "withBusy(" in region, (
        f"{label}（{template_name}）のハンドラが共通部品 "
        "withBusy を使っていません（処理中表示が統一されて"
        "いません）"
    )


# ------------------------------------------- base.html の骨格

def _busy_region():
    """base.html の withBusy の定義域."""
    base = _template("base.html")
    m = re.search(
        r"(?:async\s+)?function\s+withBusy|withBusy\s*=",
        base,
    )
    assert m, (
        "base.html の共通スクリプトに withBusy の定義が"
        "ありません（処理中表示の骨格が集約されていません）"
    )
    start = m.start()
    ends = [
        pos
        for marker in (
            "\n  // Modern modal dialog",
            "\n  // Delete / cancel flow",
            "\n  // Form dialog shell",
            "\n  function showDialog",
            "\n  async function runDeleteFlow",
            "\n  function openFormDialog",
        )
        if (pos := base.find(marker, start + 1)) != -1
    ]
    end = min(ends) if ends else start + 4000
    return base[start:end]


def test_base_defines_with_busy():
    region = _busy_region()
    header = region[:300]
    for param in ("btn", "fn", "busyLabel"):
        assert param in header, (
            f"withBusy の引数に {param} がありません"
            "（withBusy(btn, fn, busyLabel) の形であること）"
        )


def test_busy_disables_button_and_swaps_label():
    region = _busy_region()
    assert re.search(r"\.disabled\s*=\s*true", region), (
        "withBusy がボタンを無効化（disabled = true）して"
        "いません"
    )
    assert re.search(
        r"(?:textContent|innerText)\s*=\s*busyLabel", region
    ), (
        "withBusy がラベルを busyLabel に差し替えていません"
    )
    assert "処理中…" in region, (
        "busyLabel 省略時の既定ラベル「処理中…」がありません"
    )
    assert re.search(
        r"(?:const|let|var)\s+\w+\s*=\s*btn\.(?:textContent|innerText)",
        region,
    ), (
        "withBusy が差し替え前のラベルを控えていません"
        "（元に戻せません）"
    )


def test_busy_awaits_fn_and_returns_result():
    region = _busy_region()
    assert re.search(
        r"return\s+await\s+fn\s*\(|=\s*await\s+fn\s*\(", region
    ), (
        "withBusy が fn() を await していません"
    )
    assert "return" in region, (
        "withBusy が fn() の戻り値を返していません"
    )


def test_busy_restores_button_in_finally():
    region = _busy_region()
    finally_at = region.find("finally")
    assert finally_at != -1, (
        "withBusy に finally がありません（失敗時にもボタンが"
        "戻る形になっていません）"
    )
    tail = region[finally_at:]
    assert re.search(r"\.disabled\s*=\s*false", tail), (
        "finally でボタンの無効化を戻していません"
    )
    assert re.search(r"(?:textContent|innerText)\s*=", tail), (
        "finally でラベルを元に戻していません"
    )


def test_rendered_page_includes_with_busy(client, db):
    page = client.get("/settings").text
    assert "withBusy" in page, (
        "描画された画面に withBusy の定義が含まれていません"
        "（base.html の共通スクリプトに置かれていません）"
    )


# --------------------------- インポート（dashboard）の移行

def test_import_uses_with_busy_on_button():
    region = _import_region(_template("dashboard.html"))
    assert "withBusy(importRunBtn" in region, (
        "インポート（dashboard.html）のハンドラが "
        "withBusy(importRunBtn, ...) の形になっていません"
    )
    assert "importRunBtn.disabled = true" not in region, (
        "インポートに手動の無効化が残っています"
        "（withBusy への置き換えが済んでいません）"
    )


# --------------------------- 候補の登録（candidates）の移行

def test_candidate_register_uses_with_busy_with_label():
    region = _candidate_register_region(_template("candidates.html"))
    assert "withBusy(submitBtn" in region, (
        "候補の登録（candidates.html）のハンドラが "
        "withBusy(submitBtn, ...) の形になっていません"
    )
    assert "取得中…" in region, (
        "候補の登録の処理中ラベル「取得中…」が busyLabel で"
        "渡されていません"
    )
    assert "submitBtn.disabled = true" not in region, (
        "候補の登録に手動の無効化が残っています"
        "（withBusy への置き換えが済んでいません）"
    )
    assert "submitBtn.textContent = '取得中…'" not in region, (
        "候補の登録に手動のラベル差し替えが残っています"
        "（withBusy への置き換えが済んでいません）"
    )


# ----------------- 削除・取消は withBusy で包んで runDeleteFlow

DELETE_HANDLERS = [
    ("history.html", _cancel_region, "取引履歴の注文の取消"),
    ("history.html", _history_delete_region, "取引履歴の履歴の削除"),
    ("history.html", _stock_event_delete_region, "株式イベントの削除"),
    ("candidates.html", _candidate_delete_region, "購入候補の削除"),
    ("settings.html", _broker_delete_region, "証券会社の削除"),
]


@pytest.mark.parametrize(
    "template_name,region_fn,label",
    DELETE_HANDLERS,
    ids=[h[2] for h in DELETE_HANDLERS],
)
def test_delete_handler_wraps_flow_in_with_busy(
    template_name, region_fn, label
):
    region = region_fn(_template(template_name))
    assert "runDeleteFlow" in region, (
        f"{label}（{template_name}）のハンドラが runDeleteFlow "
        "を使っていません"
    )
    assert "withBusy(" in region, (
        f"{label}（{template_name}）のハンドラが削除・取消の"
        "実行を withBusy で包んでいません（送信ボタンの無効化が"
        "全操作必須の形になっていません）"
    )
    assert region.find("withBusy(") < region.rfind("runDeleteFlow"), (
        f"{label}（{template_name}）で withBusy が runDeleteFlow "
        "の呼び出しを包む位置にありません"
    )


# ------------------------------------------- DESIGN.md の目録

def _design_busy_entry():
    design = DESIGN_MD.read_text(encoding="utf-8")
    m = re.search(r"\*\*処理中[^\n]*\*\*", design)
    assert m, (
        "DESIGN.md 第6節の部品目録に「処理中表示」の型が"
        "定義されていません"
    )
    return design[m.start():m.start() + 700]


def test_design_catalog_defines_busy_indicator():
    entry = _design_busy_entry()
    assert "withBusy" in entry, (
        "目録の定義に骨格 withBusy への集約が書かれていません"
    )
    assert "base.html" in entry, (
        "目録の定義に骨格の置き場所（base.html の共通スクリプト）"
        "が書かれていません"
    )
    assert "無効化" in entry, (
        "目録の定義に, 処理中は送信ボタンを無効化する旨が"
        "書かれていません"
    )


def test_design_catalog_says_label_swap_and_new_ops():
    entry = _design_busy_entry()
    assert "差し替" in entry or "処理中…" in entry, (
        "目録の定義に, ラベルを処理中表示に差し替える旨が"
        "書かれていません"
    )
    assert "乗せ" in entry, (
        "目録の定義に, 新しい書き込み操作はこの形に乗せる旨が"
        "書かれていません"
    )


# ------------------------- 対象外のガード（現行で合格する）

def test_data_manual_fetch_stays_on_progress_pattern():
    # data.html の手動取得は進捗表示の型のため対象外:
    # withBusy へは寄せない.
    assert "withBusy" not in _template("data.html"), (
        "data.html の手動取得が withBusy に寄せられています"
        "（進捗表示の型が対象で, 処理中表示の対象外です）"
    )
