"""Issue #288 PR-5: 取引履歴のダイアログ共通化（監査確定5・確定6）.

期待する状態（是正項目 16〜17）:

16. 基点選択ダイアログ（baseline-choice）と株式イベント削除
    ダイアログが, 共通の openFormDialog／closeFormDialog 経由で
    開閉し, 画面側の自前の開閉・背面クリック実装が無くなること.
    - 基点選択は選択ダイアログとして残るので, 開くときは
      openFormDialog(baselineOverlay), 閉じるときは
      closeFormDialog(baselineOverlay) を使うこと.
    - 基点選択は Promise を返すダイアログであり, Esc・背面
      クリックで閉じたときも「キャンセル（null）」として
      Promise が解決しなければならない. 共通殻は
      overlay._formDialogCancel を呼ぶ決まり（base.html の
      closeFormDialogAsCancel, 他画面の動的ダイアログと同じ型）
      なので, 基点選択もそのフックを登録すること.
    - 株式イベント削除の確認オーバーレイが残る場合は, その
      開閉も openFormDialog／closeFormDialog 経由であること
      （確認自体を runDeleteFlow の confirm へ寄せてオーバーレイ
      自体が無くなる形でもよい. その場合は下の 17 のテストが
      期待を固定する）.
    - どちらの範囲にも, .show クラスの付け外し, style.display
      の直接切替, setTimeout による後片付け, 背面クリックの
      個別リスナーを残さないこと.

17. 株式イベントの削除が, 影響プレビューと確認を含めて
    runDeleteFlow の流れに乗ること.
    - runDeleteFlow への渡し方は買い・売りの削除と同じ形:
      enabled: CONFIRM_DIALOGS_ENABLED（設定がオンのときだけ
      確認が走るのは共通フロー側のゲート）.
    - 影響プレビュー（delete-preview の取得）と確認の表示は
      confirm コールバックの中で行うこと（確認の表示は
      showDialog, または殻経由で開く確認ダイアログのどちらでも
      よいが, confirm の外で済ませてはいけない）.
    - enabled: false／confirm: () => true の実行専用利用と,
      画面側の if (!CONFIRM_DIALOGS_ENABLED) の自前チェックは
      無くなること.

流儀は tests/test_dialog_shell_259.py と
tests/test_delete_flow_267.py（テンプレート実物の静的照合,
アンカーで範囲を切り分ける）に合わせる.

安いテスト経路について: ダイアログの開閉・Esc・背面クリックは
ブラウザ上の振る舞いであり, Playwright e2e のシードには
基点選択（409 応答）や株式イベント削除を通すための行が無い
ため, e2e で通すには基盤側の追加が要る. 描画確認
（client フィクスチャ経由）も試みたが, 共有テスト DB の
競合下で応答が返らず長時間終わらなかったため採らない.
そのため最も近い実行可能な確認として, 描画前のテンプレート
実物（対象スクリプトは confirm_dialogs_enabled の差し込みを
除きそのまま描画される）の静的照合で固定する（経緯は
結果ファイル ~/stock-app-work/type-audit-pr5-results.md に記録）.
"""
import re
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
TEMPLATES_DIR = REPO_ROOT / "web" / "app" / "templates"


def _template(name):
    return (TEMPLATES_DIR / name).read_text(encoding="utf-8")


def _region(text, start_marker, end_marker=None):
    """アンカーでコード範囲を切り分ける（259／267 の流儀）."""
    start = text.find(start_marker)
    assert start != -1, (
        f"範囲の起点 {start_marker!r} が見つかりません"
        "（対象コードの範囲を特定できません）"
    )
    if end_marker is None:
        return text[start:]
    end = text.find(end_marker, start + len(start_marker))
    assert end != -1, (
        f"範囲の終点 {end_marker!r} が見つかりません"
        "（対象コードの範囲を特定できません）"
    )
    return text[start:end]


def _baseline_region(text):
    # 基点選択: 節の見出しコメントから, 次の節
    # （callApiJsonOrEmpty の説明）まで.
    return _region(
        text,
        "// Baseline choice",
        "// 成功ダイアログを出す呼び出し専用",
    )


def _stock_event_delete_region(text):
    # 株式イベントの削除: 節の見出しコメントから末尾まで
    # （この節が orders.html の最後の節である）.
    return _region(text, "// Stock event deletion follows")


def _stock_delete_flow_call(region):
    """株式イベント削除の runDeleteFlow 呼び出し以降の範囲."""
    at = region.find("runDeleteFlow")
    assert at != -1, (
        "株式イベントの削除が runDeleteFlow を使っていません"
    )
    return region[at:]


# 画面側に残してはいけない自前の開閉実装のパターン.
SELF_OPEN_CLOSE_PATTERNS = [
    # .show の付け外しは共通殻だけが行う.
    (re.compile(r"classList\.add\('show'\)"), ".show を付ける処理"),
    (re.compile(r"classList\.remove\('show'\)"), ".show を外す処理"),
    # overlay の表示・非表示の直接切替は共通殻だけが行う.
    (re.compile(r"Overlay\.style\.display\s*="), "style.display の直接切替"),
    (re.compile(r"Overlay\.style\.display\s*!==|Overlay\.style\.display\s*==="),
     "style.display の直接参照"),
    # 閉じた後の後片付け（setTimeout で隠す）の個別実装.
    (re.compile(r"setTimeout\("), "setTimeout による後片付け"),
    # 背面クリックの個別配線（対象 overlay への click リスナー）.
    (re.compile(r"Overlay\.addEventListener\('click'"), "背面クリックの個別リスナー"),
]


def _assert_no_self_open_close(region, label):
    for pattern, what in SELF_OPEN_CLOSE_PATTERNS:
        m = pattern.search(region)
        assert not m, (
            f"{label}の範囲に画面側の自前の開閉実装が残っています: "
            f"{what}（{m.group(0)!r}）. 開閉は base.html の共通殻 "
            "openFormDialog／closeFormDialog に集約すること"
        )


# ------------------------------------------------- 16. 基点選択

def test_baseline_choice_dialog_markup_kept():
    # ガード（現行で合格）: 選択ダイアログ自体と選択肢ボタンは残る.
    text = _template("orders.html")
    assert 'id="baseline-choice-overlay"' in text
    for btn_id in (
        "baseline-choice-included",
        "baseline-choice-not-included",
        "baseline-choice-cancel",
    ):
        assert f'id="{btn_id}"' in text, f"#{btn_id} が無くなっています"


def test_baseline_choice_opens_via_open_form_dialog():
    region = _baseline_region(_template("orders.html"))
    assert re.search(r"openFormDialog\(\s*baselineOverlay\s*\)", region), (
        "基点選択ダイアログが共通殻 openFormDialog(baselineOverlay) "
        "で開かれていません"
    )


def test_baseline_choice_closes_via_close_form_dialog():
    region = _baseline_region(_template("orders.html"))
    assert re.search(r"closeFormDialog\(\s*baselineOverlay\s*\)", region), (
        "基点選択ダイアログが共通殻 closeFormDialog(baselineOverlay) "
        "で閉じられていません"
    )


def test_baseline_choice_has_no_page_side_open_close_code():
    region = _baseline_region(_template("orders.html"))
    _assert_no_self_open_close(region, "基点選択")


def test_baseline_choice_registers_shell_cancel_hook():
    # Esc・背面クリックは共通殻が受け, キャンセル扱いは
    # overlay._formDialogCancel 経由で Promise を null 解決する
    # 決まり（base.html の closeFormDialogAsCancel）.
    region = _baseline_region(_template("orders.html"))
    hook = re.search(r"baselineOverlay\._formDialogCancel\s*=", region)
    assert hook, (
        "基点選択ダイアログが共通殻のキャンセルフック "
        "baselineOverlay._formDialogCancel を登録していません"
        "（Esc・背面クリックで閉じても Promise が解決せず, "
        "登録処理が止まったままになります）"
    )
    hook_body = region[hook.start():hook.start() + 200]
    assert "null" in hook_body, (
        "_formDialogCancel がキャンセル（null）として"
        "解決する形になっていません"
    )


def test_baseline_choice_buttons_still_resolve_choice():
    # ガード（現行で合格）: ボタンの解決値の対応は変えない.
    region = _baseline_region(_template("orders.html"))
    assert re.search(
        r"baseline-choice-included'\)\.addEventListener\('click'.*true", region
    ) or "closeBaselineChoice(true)" in region, "「含まれている」が true で解決していません"
    assert "closeBaselineChoice(false)" in region or re.search(
        r"baseline-choice-not-included'\)\.addEventListener\('click'.*false", region
    ), "「含まれていない」が false で解決していません"
    assert "closeBaselineChoice(null)" in region or re.search(
        r"baseline-choice-cancel'\)\.addEventListener\('click'.*null", region
    ), "「キャンセル」が null で解決していません"


# --------------------------------- 16. 株式イベント削除ダイアログの殻

def test_stock_event_delete_has_no_page_side_open_close_code():
    region = _stock_event_delete_region(_template("orders.html"))
    _assert_no_self_open_close(region, "株式イベントの削除")


def test_stock_event_delete_dialog_if_present_uses_shell():
    # 確認オーバーレイを残す場合は, その開閉も共通殻経由である
    # こと. オーバーレイ自体を無くして確認を runDeleteFlow の
    # confirm（showDialog 等）へ寄せる形でもよい（その場合は
    # このテストは対象なしで合格し, 17 のテストが期待を固定する）.
    text = _template("orders.html")
    if 'id="stock-event-delete-overlay"' not in text:
        return
    region = _stock_event_delete_region(text)
    assert re.search(r"openFormDialog\(\s*seDeleteOverlay\s*\)", region), (
        "株式イベント削除ダイアログが残っていますが, 共通殻 "
        "openFormDialog で開かれていません"
    )
    assert re.search(r"closeFormDialog\(\s*seDeleteOverlay\s*\)", region), (
        "株式イベント削除ダイアログが残っていますが, 共通殻 "
        "closeFormDialog で閉じられていません"
    )


def test_stock_event_delete_registers_shell_cancel_hook():
    # Esc・背面クリックは共通殻が受け, キャンセル扱いは
    # overlay._formDialogCancel 経由で確認 Promise を false
    # 解決する決まり（基点選択側の test_baseline_choice_
    # registers_shell_cancel_hook と同型）.
    # フックが無いと共通殻が直接 closeFormDialog を呼び,
    # 確認 Promise が解決せず busy ガードが解放されない.
    region = _stock_event_delete_region(_template("orders.html"))
    hook = re.search(r"seDeleteOverlay\._formDialogCancel\s*=", region)
    assert hook, (
        "株式イベント削除ダイアログが共通殻のキャンセルフック "
        "seDeleteOverlay._formDialogCancel を登録していません"
        "（Esc・背面クリックで閉じても確認 Promise が解決せず, "
        "削除処理が止まったままになります）"
    )
    hook_body = region[hook.start():hook.start() + 200]
    assert "closeStockEventDelete" in hook_body, (
        "_formDialogCancel が取消（false）として解決する "
        "closeStockEventDelete を呼ぶ形になっていません"
    )


def test_stock_event_delete_buttons_still_resolve_confirmation():
    # ガード: ボタンと取消経路の解決値の対応は変えない.
    # 「削除する」=true（runDeleteFlow が action へ進む）,
    # 取消・Esc・背面クリック=false（action へ進まない）.
    region = _stock_event_delete_region(_template("orders.html"))
    assert re.search(
        r"function settleStockEventDelete\(confirmed\)\s*\{[^}]*"
        r"stockEventDeleteResolve\(confirmed\)", region
    ), "settleStockEventDelete が確認 Promise を解決していません"
    assert re.search(
        r"stock-event-delete-apply'\)\.addEventListener\('click',"
        r"\s*\(\)\s*=>\s*settleStockEventDelete\(true\)\)", region
    ), "「削除する」が true で解決していません"
    assert re.search(
        r"function closeStockEventDelete\(\)\s*\{\s*"
        r"settleStockEventDelete\(false\);\s*\}", region
    ), "取消（closeStockEventDelete）が false で解決していません"
    assert re.search(
        r"stock-event-delete-cancel'\)\.addEventListener\('click',"
        r"\s*closeStockEventDelete\)", region
    ), "取消ボタンが closeStockEventDelete に配線されていません"


# --------------------------------- 17. 株式イベント削除と runDeleteFlow

def test_stock_event_delete_enabled_comes_from_setting():
    # Issue #295: confirm_dialogs_enabled was abolished; the flow is
    # always enabled (enabled: true), like every other delete flow.
    region = _stock_event_delete_region(_template("orders.html"))
    call = _stock_delete_flow_call(region)
    assert re.search(r"enabled:\s*true\b", call), (
        "株式イベントの削除の runDeleteFlow に "
        "enabled: true が渡されていません"
        "（確認ダイアログは常に出す形に統一すること）"
    )
    assert "CONFIRM_DIALOGS_ENABLED" not in call


def test_stock_event_delete_not_execution_only_flow():
    region = _stock_event_delete_region(_template("orders.html"))
    call = _stock_delete_flow_call(region)
    assert not re.search(r"enabled:\s*false\b", call), (
        "株式イベントの削除が enabled: false で runDeleteFlow を"
        "実行専用に使っています"
    )
    assert not re.search(r"confirm:\s*\(\s*\)\s*=>\s*true\b", call), (
        "株式イベントの削除が confirm: () => true で共通フロー側の"
        "確認を無効化しています"
    )


def test_stock_event_delete_no_page_side_confirm_flag_check():
    region = _stock_event_delete_region(_template("orders.html"))
    assert not re.search(r"if\s*\(\s*!\s*CONFIRM_DIALOGS_ENABLED\s*\)", region), (
        "株式イベントの削除に画面側の "
        "if (!CONFIRM_DIALOGS_ENABLED) の自前チェックが残っています"
        "（設定の扱いは runDeleteFlow の enabled ゲートに寄せること）"
    )
    # 設定の分岐で削除実行関数を直接呼ぶ形も自前チェックと同等.
    assert not re.search(
        r"CONFIRM_DIALOGS_ENABLED[\s\S]{0,120}?await\s+execute\w*Delete", region
    ), "設定オフの分岐で削除を直接実行しています（共通フローを経由すること）"


def test_stock_event_delete_preview_and_confirm_inside_confirm():
    region = _stock_event_delete_region(_template("orders.html"))
    call = _stock_delete_flow_call(region)
    confirm_at = call.find("confirm:")
    assert confirm_at != -1, "runDeleteFlow に confirm が渡されていません"
    action_at = call.find("action:", confirm_at)
    assert action_at != -1, "runDeleteFlow に action が渡されていません"
    confirm_body = call[confirm_at:action_at]
    assert "delete-preview" in confirm_body, (
        "影響プレビュー（delete-preview の取得）が runDeleteFlow の "
        "confirm の中で行われていません（確認の外でプレビューを"
        "済ませてから実行だけを渡す形は不可）"
    )
    assert "showDialog" in confirm_body or "openFormDialog" in confirm_body, (
        "確認の表示が runDeleteFlow の confirm の中で行われていません"
        "（showDialog, または共通殻で開く確認ダイアログで見せること）"
    )
    # プレビュー取得は confirm の中だけにあること（confirm の外で
    # 済ませていないこと）は上の confirm_body の照合で固定する.


def test_stock_event_delete_action_inside_flow():
    region = _stock_event_delete_region(_template("orders.html"))
    call = _stock_delete_flow_call(region)
    action_at = call.find("action:")
    assert action_at != -1
    action_body = call[action_at:]
    assert "DELETE" in action_body, (
        "株式イベントの削除実行（DELETE）が runDeleteFlow の "
        "action の中で行われていません"
    )
    assert "/api/v1/stock-events/" in action_body, (
        "action の削除先が /api/v1/stock-events/ になっていません"
    )


def test_stock_event_delete_single_run_delete_flow_call():
    region = _stock_event_delete_region(_template("orders.html"))
    count = region.count("runDeleteFlow(")
    assert count == 1, (
        f"株式イベントの削除の範囲に runDeleteFlow の呼び出しが "
        f"{count} 件あります（プレビュー・確認・実行・結果を "
        "1つの共通フローにまとめること）"
    )


def test_stock_event_delete_keeps_preview_and_result_wording():
    # ガード: 変えないもの. プレビューの取得先と結果文言は現行のまま.
    region = _stock_event_delete_region(_template("orders.html"))
    assert "delete-preview" in region, "影響プレビューの取得が無くなっています"
    assert "現在の保有への影響はありません" in region, (
        "影響なしの場合のプレビュー文言が変わっています"
    )
    assert "削除しました" in region, "結果ダイアログの文言が変わっています"
    assert "を削除しました。" in region, "結果文言（〜を削除しました。）が変わっています"


def test_stock_event_delete_keeps_busy_guard():
    # ガード（#267 要対応1の回帰防止と同趣旨）: 処理中の再入を
    # 止める仕組み（専用フラグか withBusy）が残ること.
    region = _stock_event_delete_region(_template("orders.html"))
    assert "withBusy" in region or re.search(
        r"if\s*\(\s*stockEventDeleteBusy\s*\)\s*return\s*;", region
    ), "処理中の再入を止める仕組みが無くなっています"
