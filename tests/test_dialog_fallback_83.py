"""Issue #83: 成功ダイアログ文言のフォールバック（テスト作成担当・Red）。

起源は PR #62／#63 のレビュー推奨。追加・登録系の成功ダイアログは
応答 JSON のフィールド（code / name / 件数など）から文言を組み立てるが、
応答のパースに失敗したりフィールドが欠けたりすると、裸の補間のままでは
「undefined undefined を登録しました。」のような文言が出る。最悪の場合
（dashboard のインポート結果）はパース自体に .catch が無く、例外で
ダイアログ自体が出ない。

調査で列挙した、応答 JSON から成功ダイアログ文言を組み立てる箇所:

1. candidates.html 候補登録:
   ``d.code + ' ' + d.name + ' を登録しました。'``
   （.catch はあるが d={} になり得て、code/name は裸）
2. dashboard.html 保有株の追加:
   ``d.code + ' ' + d.name + ' を追加しました。'``（同上）
3. dashboard.html 保有株インポート結果:
   ``const s = await r.json();``（.catch なし）に続き
   ``'取り込み ' + s.baselines + ' 件／失敗 ' + s.failed + ' 件'``
   （パース失敗時は例外でダイアログが出ず、欠落時は undefined）
4. history.html 購入の追加（postWithBaselineChoice 経由）:
   ``d.code + ' ' + d.name + ' の購入を追加しました。'``
5. history.html 売却の追加（同経由）:
   ``d.code + ' ' + d.name + ' の売却を追加しました。'``
6. history.html 約定の追加（同経由）:
   ``d.code + ' ' + d.name + ' に約定を追加しました。'``
7. history.html 履歴の取消（base.html の apiJson 経由）:
   ``d.code + ' ' + d.name + ' の' + label + 'を取り消しました。'``
8. history.html 株式イベントの追加（apiJson 経由）:
   ``d.code + ' の株式イベントを追加しました。'`` と、単価付け替え時の
   ``d.used_price_date`` / ``d.used_price`` から作る文言
   （used_price は null チェックがあるが used_price_date は裸）

成功系と同じ組み立て（dataset 由来）をしている箇所として含めるもの:

9. candidates.html 候補の削除成功:
   ``code + ' ' + btn.dataset.name + ' を削除しました。'``
   （確認ダイアログ側は ``(btn.dataset.name || '')`` とガード済みなのに
   成功側だけ裸）
10. history.html 履歴の削除成功:
    ``btn.dataset.code + ' ' + btn.dataset.name + ' の…を削除しました。'``
11. history.html 株式イベントの削除成功:
    ``dataset.kindLabel + '（' + dataset.code + ' ' + dataset.name + '）…'``

対象外（調査済み）:
- エラー系ダイアログは ``d.detail || (...)`` のフォールバックが既にある。
- dashboard の「実績に合わせました」、history の「訂正しました」、
  settings の証券会社追加は固定文言か検証済みの入力値のみで組み立てる
  ため応答フィールドの裸補間はない。
- candidates のプレビューは ``d.name || code`` でガード済みで、
  パースも try/catch 内にある。

契約（実装の細部には結合しない）:
- 成功文言を作る式の中で、応答フィールド（または dataset）を
  フォールバックなしに裸で補間していないこと。具体的には、その式に
  フィールド参照が残る場合は、各参照の直後に ``||`` / ``??`` /
  三項演算子などのフォールバックが続くこと。フィールド参照自体が
  無い形（手元の入力値・dataset 以外の検証済み値・固定文言・
  フォールバック付きの局所変数への代入など）も合格とする。
  フォールバック文言の具体形は実装担当の裁量とする。
- 応答 JSON に依存する成功ダイアログでは、パース失敗が捕捉されて
  いること（``.json().catch(...)``、またはハンドラ／ヘルパー内の
  catch 節）。dashboard インポートと、history が使うヘルパー
  （postWithBaselineChoice）は現行では捕捉が無く、ここが失敗する想定。
- ただし共通ヘルパー base.html の apiJson 自体はパース失敗を
  握りつぶさないこと（レビュー要対応 #83）。プレビュー系の呼び出し元
  （履歴削除プレビュー／訂正プレビュー／株式イベント削除プレビュー）が
  apiJson に依存しており、成功応答のパース失敗時は従来どおり例外で
  中断し、プレビューなしに削除・訂正へ進めないことが安全性を決める
  事実である。成功ダイアログ側のフォールバックは、ダイアログを出す
  呼び出し側（history.html 内の callApiJsonOrEmpty ラッパー経由）で
  完結させること。
- 既にガード済みの箇所（候補登録・保有追加の .catch、
  インポート結果の failures / discrepancies の真偽チェック）は
  回帰ピンとして現行でも合格する想定。

Red の確認（想定）: 裸補間の各テストと、パース捕捉のうち
インポート／ヘルパー分のテストが AssertionError で失敗する。
"""
import re
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent
TEMPLATES_DIR = REPO_ROOT / "web" / "app" / "templates"


def _read(name):
    return (TEMPLATES_DIR / name).read_text(encoding="utf-8")


def _region(text, start_anchor, end_anchor):
    start = text.index(start_anchor)
    end = text.index(end_anchor, start)
    return text[start:end]


def _line_with(text, needle):
    for line in text.splitlines():
        if needle in line:
            return line
    raise AssertionError(f"no line containing {needle!r} found")


def _bare_accesses(expr, accesses):
    """Field accesses in *expr* with no fallback right after them.

    An access counts as guarded when the token right after it is
    ``||``, ``??`` or a ternary ``?`` (e.g. ``(d.code || code)``,
    ``d.name ?? ''``, ``d.code ? d.code : ''``). Accesses that do not
    appear at all (local variable / fixed wording / helper call)
    are fine by construction.
    """
    bare = []
    for access in accesses:
        for m in re.finditer(re.escape(access) + r"\b", expr):
            suffix = expr[m.end():m.end() + 24]
            if re.match(r"\s*(\|\||\?\?|\?)", suffix):
                continue
            bare.append(access)
    return bare


def _assert_no_bare(expr, accesses, label):
    bare = _bare_accesses(expr, accesses)
    assert not bare, (
        f"{label}: success-dialog wording interpolates "
        f"{sorted(set(bare))} with no fallback; when the response "
        "parse fails or the field is missing this renders as "
        "'undefined' in the dialog. Give each field a fallback "
        "(e.g. ``||`` with the typed-in value or an empty/fixed "
        f"wording). Expression: {expr.strip()!r}"
    )


def _parse_is_caught(*regions):
    """True when any region catches a JSON parse failure."""
    for region in regions:
        if ".json().catch(" in region:
            return True
        if re.search(r"\bcatch\s*(\(|{)", region):
            return True
    return False


# ------------------------------------------------------- region helpers

def _candidate_register():
    return _region(
        _read("candidates.html"),
        "getElementById('candidate-form')",
        "openCandidateEditor",
    )


def _holding_add():
    return _region(
        _read("dashboard.html"),
        "getElementById('holding-add-save')",
        "const alignOverlay",
    )


def _holding_import():
    return _region(
        _read("dashboard.html"),
        "importRunBtn.addEventListener",
        "const KIND_LABEL",
    )


def _post_helper():
    return _region(
        _read("history.html"),
        "async function postWithBaselineChoice",
        "document.getElementById('buy-form')",
    )


def _api_json_helper():
    return _region(
        _read("base.html"),
        "async function apiJson",
        "function showDialog",
    )


def _buy_form():
    return _region(
        _read("history.html"),
        "getElementById('buy-form')",
        "getElementById('sell-form')",
    )


def _sell_form():
    return _region(
        _read("history.html"),
        "getElementById('sell-form')",
        "querySelectorAll('[data-cancel]')",
    )


def _cancel_handler():
    return _region(
        _read("history.html"),
        "querySelectorAll('[data-cancel]')",
        "querySelectorAll('[data-del]')",
    )


def _exec_form():
    return _region(
        _read("history.html"),
        "getElementById('exec-form')",
        "let correctTarget",
    )


def _api_json_or_empty():
    return _region(
        _read("history.html"),
        "async function callApiJsonOrEmpty",
        "async function postWithBaselineChoice",
    )


def _delete_preview_handler():
    return _region(
        _read("history.html"),
        "querySelectorAll('[data-del]')",
        "querySelectorAll('[data-exec]')",
    )


def _correction_preview_handler():
    return _region(
        _read("history.html"),
        "correctForm.addEventListener('submit'",
        "correctApply.addEventListener",
    )


def _stock_event_delete_preview_handler():
    return _region(
        _read("history.html"),
        "querySelectorAll('[data-stock-event-del]')",
        "getElementById('stock-event-delete-cancel')",
    )


def _stock_event_form():
    return _region(
        _read("history.html"),
        "getElementById('stock-event-form').addEventListener",
        "querySelectorAll('[data-stock-event-del]')",
    )


# ------------------------------------- 1-2. candidates / dashboard add

def test_candidate_register_message_fields_have_fallback():
    line = _line_with(_candidate_register(), "を登録しました。")
    _assert_no_bare(line, ["d.code", "d.name"], "candidate register")


def test_holding_add_message_fields_have_fallback():
    line = _line_with(_holding_add(), "を追加しました。")
    _assert_no_bare(line, ["d.code", "d.name"], "holding add")


def test_candidate_register_parse_failure_is_caught():
    # Regression pin (already true): .json().catch(() => ({})).
    assert _parse_is_caught(_candidate_register())


def test_holding_add_parse_failure_is_caught():
    # Regression pin (already true): .json().catch(() => ({})).
    assert _parse_is_caught(_holding_add())


# ------------------------------------------------ 3. dashboard import

def test_import_result_counts_have_fallback():
    line = _line_with(_holding_import(), "取り込み ")
    _assert_no_bare(line, ["s.baselines", "s.failed"], "holding import")


def test_import_result_parse_failure_is_caught():
    region = _holding_import()
    # A catch clause anywhere in the handler would capture it; the
    # handler currently has only try/finally, which does not catch.
    if re.search(r"(?<![\w.])catch\s*(\(|{)", region):
        return
    # Otherwise every .json() parse in the handler must carry its
    # own .catch: the error branch already does, the success branch
    # (`const s = await r.json();`) does not.
    uncaught = [
        m.start() for m in re.finditer(r"\.json\(\)", region)
        if not region[m.end():].lstrip().startswith(".catch(")
    ]
    assert not uncaught, (
        "the import result dialog parses the response with a bare "
        "`await r.json()`: a parse failure throws (the surrounding "
        "block is try/finally, which does not catch), so no result "
        "dialog is shown at all. Catch the parse failure (e.g. "
        ".json().catch(() => ({})) or a catch clause) so the dialog "
        "can fall back to a fixed wording / zero counts."
    )


def test_import_result_lists_are_truthiness_guarded():
    # Regression pin (already true): the optional lists are only
    # read behind a truthiness check, so a missing list is safe.
    region = _holding_import()
    assert "s.failures && s.failures.length" in region
    assert "s.discrepancies && s.discrepancies.length" in region


# ------------------------------------------- 4-8. history (via helpers)

@pytest.mark.parametrize(
    "region_fn,needle,label",
    [
        (_buy_form, "の購入を追加しました。", "buy add"),
        (_sell_form, "の売却を追加しました。", "sell add"),
        (_exec_form, "に約定を追加しました。", "execution add"),
        (_cancel_handler, "を取り消しました。", "history cancel"),
    ],
)
def test_history_message_fields_have_fallback(region_fn, needle, label):
    line = _line_with(region_fn(), needle)
    _assert_no_bare(line, ["d.code", "d.name"], label)


def test_stock_event_add_message_code_has_fallback():
    line = _line_with(_stock_event_form(), "の株式イベントを追加しました。")
    _assert_no_bare(line, ["d.code"], "stock-event add")


def test_stock_event_reprice_message_date_has_fallback():
    # The reprice wording is rebuilt from d.used_price_date; the
    # existing guard only checks d.used_price, so a missing date
    # still yields a broken (NaN) wording.
    line = _line_with(_stock_event_form(), "d.used_price_date")
    _assert_no_bare(line, ["d.used_price_date"], "stock-event reprice")


def test_post_helper_parse_failure_is_caught():
    # Buys / sales / executions reach the success dialog through
    # postWithBaselineChoice, whose success path is a bare
    # `return r.json();`: a parse failure throws before any dialog.
    assert _parse_is_caught(_post_helper(), _buy_form(), _sell_form(),
                            _exec_form()), (
        "postWithBaselineChoice returns r.json() with no parse "
        "capture, and its callers have no catch either; a parse "
        "failure must be caught (helper or caller) so the success "
        "dialog can use its fallback wording."
    )


def test_api_json_parse_failure_propagates():
    # Review must-fix (#83): the shared apiJson helper must NOT
    # swallow a success-response parse failure. Preview callers
    # (history delete-preview, correction-preview, stock-event
    # delete-preview) depend on apiJson: when the body cannot be
    # parsed the handler must abort as before, so no preview is
    # shown and deletion / correction cannot proceed on unknown
    # impact (previously {} made both shares undefined-equal and
    # the preview claimed "no impact on current holdings").
    helper = _api_json_helper()
    assert ".json().catch(" not in helper, (
        "apiJson in base.html catches the JSON parse failure and "
        "returns {}; that leaks into the preview callers, which "
        "then display an 'unknown' preview as 'no impact'. Keep "
        "apiJson strict (bare r.json()) and confine the fallback "
        "to the success-dialog callers."
    )
    assert not re.search(r"\bcatch\s*(\(|{)", helper), (
        "apiJson in base.html must not catch at all on the success "
        "path; a parse failure must propagate to its callers."
    )
    assert "r.json()" in helper
    for label, region in [
        ("history delete-preview", _delete_preview_handler()),
        ("correction-preview", _correction_preview_handler()),
        (
            "stock-event delete-preview",
            _stock_event_delete_preview_handler(),
        ),
    ]:
        assert "delete-preview" in region or "correction-preview" in region
        assert "apiJson(" in region, label
        assert "callApiJsonOrEmpty" not in region, (
            f"{label} must call apiJson directly so a parse failure "
            "aborts before any preview / confirmation is shown."
        )
        assert not re.search(r"\bcatch\s*(\(|{)", region), (
            f"{label} must not catch a parse failure from apiJson."
        )


def test_success_dialog_api_json_callers_use_local_fallback():
    # The success-dialog fallback for apiJson callers (cancel,
    # stock-event add, and the baseline-choice retry inside
    # postWithBaselineChoice) is confined to the caller side in
    # history.html via the callApiJsonOrEmpty wrapper: it converts
    # only the parse failure (SyntaxError from r.json()) to {}
    # and rethrows everything else (HTTP errors already shown
    # by apiJson).
    wrapper = _api_json_or_empty()
    assert "await apiJson(" in wrapper
    assert re.search(r"\bcatch\s*(\(|{)", wrapper)
    assert "SyntaxError" in wrapper
    assert "return {}" in wrapper
    assert "throw e" in wrapper
    assert "callApiJsonOrEmpty(" in _cancel_handler(), (
        "cancel success dialog must go through the caller-side "
        "fallback wrapper, not apiJson directly."
    )
    assert "callApiJsonOrEmpty(" in _stock_event_form(), (
        "stock-event add success dialog must go through the "
        "caller-side fallback wrapper, not apiJson directly."
    )
    assert "callApiJsonOrEmpty(" in _post_helper(), (
        "the baseline-choice retry in postWithBaselineChoice "
        "feeds success dialogs and must go through the caller-side "
        "fallback wrapper, not apiJson directly."
    )


# --------------------------------- 9-11. dataset-based success dialogs

def test_candidate_delete_message_name_has_fallback():
    region = _region(
        _read("candidates.html"),
        "querySelectorAll('[data-del-candidate]')",
        "</script>",
    )
    line = _line_with(region, "を削除しました。")
    _assert_no_bare(line, ["btn.dataset.name"], "candidate delete")


def test_history_delete_message_fields_have_fallback():
    region = _region(
        _read("history.html"),
        "querySelectorAll('[data-del]')",
        "querySelectorAll('[data-exec]')",
    )
    line = _line_with(region, "を削除しました。")
    _assert_no_bare(
        line, ["btn.dataset.code", "btn.dataset.name"], "history delete"
    )


def test_stock_event_delete_message_fields_have_fallback():
    region = _region(
        _read("history.html"),
        "querySelectorAll('[data-stock-event-del]')",
        "</script>",
    )
    line = _line_with(region, "を削除しました。")
    _assert_no_bare(
        line,
        [
            "stockEventDeleteBtn.dataset.kindLabel",
            "stockEventDeleteBtn.dataset.code",
            "stockEventDeleteBtn.dataset.name",
        ],
        "stock-event delete",
    )
