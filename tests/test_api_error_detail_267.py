"""Issue #267 PR-1 (判断5): エラー表示をサーバの理由 (detail) に統一.

仕様の正は Issue #267 の判断5 (良いメッセージの条件 (1)(2) を受け,
エラー表示はサーバの理由 (detail) を出す方に統一する):

- base.html の共通部品 apiJson は現行, 失敗時に
  failMsg + '（status）' だけをダイアログに出し, レスポンス JSON の
  detail を読まない. 各画面の直書き fetch のエラー分岐は, detail を
  出すもの・出さないもの・配列 detail をそのまま出す危険な書き方
  (d.detail || …) が混在する.
- 変更後は base.html に共通ヘルパー
  apiFailureMessage(body, status, failMsg) を置く:
  - body.detail が空でない文字列ならその文字列を返す.
  - それ以外 (detail が無い・配列・空文字) は
    failMsg + '（' + status + '）' を返す.
  - 422 の検証エラー配列はそのまま表示しない.
- apiJson は失敗時にレスポンスボディの JSON を読み (読めなければ
  null), タイトル「エラー」のダイアログに apiFailureMessage の
  結果を出し, 従来どおり Error を投げる.
- 次の直書き fetch のエラー分岐を apiFailureMessage 経由に移行する:
  - history.html の postWithBaselineChoice の非409エラー経路
    (現行は failMsg + status のみ)
  - dashboard.html: 保有株の追加 / 実績に合わせる / インポート
    (現行は d.detail || 汎用文で配列に弱い), 判断の保存
    (現行は detail を出さない), 保有イベント履歴の取得失敗
    (現行は detail を出さない)
  - candidates.html: 候補の編集 / 削除の失敗
    (現行は d.detail || 汎用文)
  - benefit_memos.html: メモ編集の失敗 (現行は d.detail || 汎用文)
  - master.html: マスタ追加の失敗
    (現行は typeof チェックを直書き)

対象外 (現行維持. このファイルでは固定しないし触らない):
- candidates のコード確認プレビューのインライン表示
  (err.detail || … はプレビュー内の表示で移行対象ではない)
- candidates の候補登録 (この PR の移行対象は編集 / 削除のみ)
- dashboard の保有状態の訂正プレビュー内のインライン表示
- master 編集と settings 証券会社の 422 専用文言の分岐
  (master 編集の typeof d.detail 直書きは 422 専用文言と一体の
  ため対象外. チェックはマスタ追加の範囲だけに限定する)

チェックの範囲の切り分けは test_dialog_shell_259.py と同じ流儀で,
移行対象のコード範囲 (関数名・fetch 先 URL・イベント配線のアンカー
から次のアンカーまで) だけを対象にし, 対象外のコードで構造的に
合格できなくならないようにする.
"""
import re
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent
TEMPLATES_DIR = REPO_ROOT / "web" / "app" / "templates"


def _template(name):
    return (TEMPLATES_DIR / name).read_text(encoding="utf-8")


def _base():
    return _template("base.html")


def _region(text, start_marker, end_marker=None):
    """start_marker から end_marker の直前まで (無ければ末尾) の範囲."""
    start = text.find(start_marker)
    assert start != -1, f"範囲の起点 {start_marker!r} が見つかりません"
    if end_marker is None:
        return text[start:]
    end = text.find(end_marker, start + len(start_marker))
    assert end != -1, f"範囲の終点 {end_marker!r} が見つかりません"
    return text[start:end]


def _function_region(text, func_name):
    """関数の定義域 (定義の開始から次のトップレベル function まで)."""
    start = text.find(f"function {func_name}")
    assert start != -1, f"{func_name} の定義が見つかりません"
    nxt = text.find("\n  function ", start + 1)
    nxt2 = text.find("\n  async function ", start + 1)
    ends = [pos for pos in (nxt, nxt2) if pos != -1]
    return text[start:min(ends) if ends else len(text)]


# ------------------------------------------- base.html の共通ヘルパー

def _helper_region():
    """base.html の apiFailureMessage の定義域."""
    base = _base()
    start = base.find("function apiFailureMessage")
    assert start != -1, (
        "base.html の共通スクリプトに apiFailureMessage がありません"
        "(エラー表示の共通ヘルパーが集約されていません)"
    )
    nxt = base.find("\n  function ", start + 1)
    nxt2 = base.find("\n  async function ", start + 1)
    ends = [pos for pos in (nxt, nxt2) if pos != -1]
    return base[start:min(ends) if ends else len(base)]


def test_base_defines_api_failure_message_helper():
    base = _base()
    assert "function apiFailureMessage(body, status, failMsg)" in base, (
        "base.html に共通ヘルパー apiFailureMessage(body, status, "
        "failMsg) がありません"
    )


def test_helper_returns_string_detail_as_is():
    region = _helper_region()
    # 文字列 detail をそのまま返す分岐: typeof の文字列チェックで
    # 絞った上で detail を返す形であること (配列 detail を素通り
    # させないための要).
    assert re.search(r"typeof\s+\w+\.detail\s*===\s*'string'", region) or \
        re.search(r'typeof\s+\w+\.detail\s*===\s*"string"', region), (
        "apiFailureMessage に detail が文字列かどうかを判定する"
        "分岐がありません (配列 detail がそのまま表示されます)"
    )
    assert re.search(r"return\s+\w+\.detail\b", region), (
        "apiFailureMessage が文字列 detail をそのまま返していません"
    )
    # 空文字は detail として扱わない (文字列チェックと detail 自体の
    # 真偽判定が組み合わさっていること).
    assert re.search(r"typeof\s+\w+\.detail\s*===\s*'string'\s*&&\s*\w+\.detail", region) or \
        re.search(r'typeof\s+\w+\.detail\s*===\s*"string"\s*&&\s*\w+\.detail', region), (
        "apiFailureMessage が空文字の detail を汎用文に落とす判定に"
        "なっていません (空でない文字列のときだけ返すこと)"
    )


def test_helper_falls_back_to_fail_msg_and_status():
    region = _helper_region()
    # detail が無い・配列・空文字のときの汎用文は
    # failMsg + '（' + status + '）' の形であること. 配列 detail の
    # 422 検証エラーは, この汎用文に落ちることで表示されない.
    assert "failMsg + '（' + status + '）'" in region or \
        'failMsg + "（" + status + "）"' in region or \
        re.search(r"failMsg\s*\+\s*['\"]（['\"]\s*\+\s*status\s*\+\s*['\"]）['\"]", region), (
        "apiFailureMessage の汎用文が failMsg + '（' + status + '）' "
        "の形になっていません"
    )
    # detail を無条件に返す分岐 (配列がそのまま出る形) が無いこと:
    # detail の return は文字列チェックの内側にあるはずで, 少なくとも
    # ヘルパー全体で detail の参照は文字列チェック付きの箇所に
    # 限られる.
    for m in re.finditer(r"return\s+\w+\.detail\b", region):
        before = region[:m.start()]
        assert "typeof" in before[before.rfind("if"):], (
            "apiFailureMessage に文字列チェック無しで detail を"
            "返す分岐があります (配列 detail がそのまま表示されます)"
        )


def test_api_json_uses_helper_and_reads_body():
    base = _base()
    region = _function_region(base, "apiJson")
    assert "apiFailureMessage(" in region, (
        "apiJson が apiFailureMessage を使っていません "
        "(失敗時にサーバの理由 (detail) が表示されません)"
    )
    # 失敗時にレスポンスボディの JSON を読むこと (読めなければ
    # null / {} に落としてヘルパーへ渡す).
    assert "r.json()" in region or ".json()" in region, (
        "apiJson が失敗時にレスポンスボディの JSON を読んでいません"
    )
    # ダイアログのタイトルは従来どおり「エラー」で, 失敗時は
    # 従来どおり Error を投げること.
    assert "title: 'エラー'" in region or 'title: "エラー"' in region, (
        "apiJson の失敗ダイアログのタイトルが「エラー」ではありません"
    )
    assert "showDialog" in region, (
        "apiJson が失敗時に showDialog でダイアログを出していません"
    )
    assert "throw new Error(" in region, (
        "apiJson が失敗時に Error を投げていません (従来の契約)"
    )
    # 従来の detail を読まない直書き (failMsg + status のみ) が
    # apiJson 内に残っていないこと.
    assert "failMsg + '（' + r.status + '）'" not in region, (
        "apiJson に detail を読まない従来の直書き "
        "(failMsg + '（' + r.status + '）') が残っています"
    )


# --------------------------------------------- 各画面の移行 (静的照合)

# 移行対象のコード範囲. (テンプレート, 範囲の起点, 範囲の終点, 表示名)
# 終点 None はファイル末尾まで.
MIGRATED_REGIONS = [
    # history: postWithBaselineChoice の非409エラー経路を含む
    # 関数全体 (409 経路の body.detail のマージはエラー表示では
    # ないため, チェックは d.detail || と直書き汎用文に限る).
    ("history.html", "function postWithBaselineChoice", None,
     "history の postWithBaselineChoice"),
    # dashboard: 保有株の追加 (次の「実績に合わせる」配線まで).
    ("dashboard.html", "fetch('/api/v1/holdings', {",
     "holding-align-overlay", "dashboard の保有株の追加"),
    # dashboard: 実績に合わせる (次のインポート配線まで).
    ("dashboard.html", "'/api/v1/holdings/' + alignId + '/align'",
     "holding-import-overlay", "dashboard の実績に合わせる"),
    # dashboard: インポート (次の定数定義まで).
    ("dashboard.html", "fetch('/api/v1/holdings/import'",
     "const KIND_LABEL", "dashboard のインポート"),
    # dashboard: 保有イベント履歴の取得失敗 (openHoldingHistory の
    # 冒頭. 訂正プレビューは対象外のため, 範囲は履歴本体の
    # エラー分岐を含む関数の先頭部分に限る).
    ("dashboard.html", "function openHoldingHistory",
     "function openBaselineCorrection", "dashboard の保有イベント履歴"),
    # dashboard: 判断の保存 (ファイル末尾まで).
    ("dashboard.html", "querySelectorAll('[data-edit-judgment]')", None,
     "dashboard の判断の保存"),
    # candidates: 候補の編集 (次の削除配線まで).
    ("candidates.html", "querySelectorAll('[data-edit-candidate]')", "querySelectorAll('[data-del-candidate]')",
     "candidates の候補の編集"),
    # candidates: 候補の削除 (ファイル末尾まで).
    ("candidates.html", "querySelectorAll('[data-del-candidate]')", None,
     "candidates の候補の削除"),
    # benefit_memos: メモ編集 (ファイル末尾まで).
    ("benefit_memos.html", "querySelectorAll('[data-edit-memo]')", None,
     "benefit_memos のメモ編集"),
    # master: マスタ追加 (次の編集配線まで. 編集は 422 専用文言の
    # 分岐と一体で対象外).
    ("master.html", "master-add-form", "querySelectorAll('[data-edit-benefit]')",
     "master のマスタ追加"),
]


def _migrated_region(template_name, start_marker, end_marker):
    text = _template(template_name)
    if template_name == "history.html" and end_marker is None:
        return _function_region(text, "postWithBaselineChoice")
    return _region(text, start_marker, end_marker)


@pytest.mark.parametrize(
    "template_name,start_marker,end_marker,label",
    MIGRATED_REGIONS,
    ids=[r[3] for r in MIGRATED_REGIONS],
)
def test_migrated_region_uses_api_failure_message(
        template_name, start_marker, end_marker, label):
    region = _migrated_region(template_name, start_marker, end_marker)
    assert "apiFailureMessage(" in region, (
        f"{label} のエラー分岐が共通ヘルパー apiFailureMessage "
        "経由になっていません (サーバの理由 (detail) の表示が"
        "統一されません)"
    )


@pytest.mark.parametrize(
    "template_name,start_marker,end_marker,label",
    MIGRATED_REGIONS,
    ids=[r[3] for r in MIGRATED_REGIONS],
)
def test_migrated_region_has_no_direct_detail_pattern(
        template_name, start_marker, end_marker, label):
    region = _migrated_region(template_name, start_marker, end_marker)
    # 配列 detail をそのまま出す危険な直書きが残っていないこと.
    assert not re.search(r"\bd\.detail\s*\|\|", region), (
        f"{label} の範囲に d.detail || の直書きが残っています "
        "(配列 detail がそのまま表示される危険があります)"
    )
    assert not re.search(r"\berr\.detail\s*\|\|", region), (
        f"{label} の範囲に err.detail || の直書きが残っています"
    )
    # detail を出さない直書きの汎用文が残っていないこと
    # (汎用文はヘルパーの failMsg + status に一本化される).
    assert "エラーが発生しました（' + r.status + '）'" not in region, (
        f"{label} の範囲に detail を出さない直書きの汎用文 "
        "(エラーが発生しました（status）) が残っています"
    )


def test_history_non409_path_no_longer_plain_fail_msg():
    text = _template("history.html")
    region = _function_region(text, "postWithBaselineChoice")
    # 非409エラー経路の従来形 (failMsg + status のみ) が
    # 残っていないこと. 409 経路の body.detail のマージは
    # エラー表示ではないので対象にしない.
    assert "failMsg + '（' + r.status + '）'" not in region, (
        "history の postWithBaselineChoice の非409エラー経路に "
        "detail を読まない従来の直書きが残っています"
    )
    assert "apiFailureMessage(" in region, (
        "history の postWithBaselineChoice が apiFailureMessage "
        "経由になっていません"
    )


def test_master_add_has_no_inline_typeof_detail():
    text = _template("master.html")
    region = _region(text, "master-add-form", "querySelectorAll('[data-edit-benefit]')")
    assert "typeof d.detail" not in region, (
        "master のマスタ追加に typeof d.detail の直書きチェックが"
        "残っています (共通ヘルパーへ寄せること)"
    )
    assert "apiFailureMessage(" in region, (
        "master のマスタ追加が apiFailureMessage 経由に"
        "なっていません"
    )


def test_dashboard_judgment_save_and_history_show_detail():
    # detail を出していなかった2箇所は, 個別に明示して固定する.
    text = _template("dashboard.html")
    judgment = _region(text, "querySelectorAll('[data-edit-judgment]')", None)
    assert "apiFailureMessage(" in judgment, (
        "dashboard の判断の保存が apiFailureMessage 経由になって"
        "いません (現行は detail を出さず汎用文のみです)"
    )
    history_region = _region(
        text, "function openHoldingHistory", "function openBaselineCorrection")
    assert "apiFailureMessage(" in history_region, (
        "dashboard の保有イベント履歴の取得失敗が "
        "apiFailureMessage 経由になっていません "
        "(現行は detail を出さず汎用文のみです)"
    )


@pytest.mark.parametrize("name", [
    "dashboard.html",
    "history.html",
    "candidates.html",
    "benefit_memos.html",
    "master.html",
])
def test_migrated_template_mentions_helper(name):
    text = _template(name)
    assert "apiFailureMessage" in text, (
        f"{name} が共通ヘルパー apiFailureMessage を使っていません"
    )


# ----------------------------------- 描画ページでもヘルパーが届くこと

@pytest.mark.parametrize("path", [
    "/", "/history", "/candidates", "/master", "/benefit-memos",
])
def test_rendered_page_includes_helper(client, db, path):
    from conftest import seed_settings, seed_stock_holding
    seed_settings(db)
    seed_stock_holding(db)
    page = client.get(path).text
    assert "function apiFailureMessage(body, status, failMsg)" in page, (
        f"{path} の描画に base.html の共通ヘルパー "
        "apiFailureMessage が含まれていません"
    )


# --------------------------- レビュー要対応 #1: 409 文字列 detail の再利用

def test_history_409_body_is_reused_in_error_path():
    """409 で読み済みの body を !r.ok 経路で再利用すること.

    レビュー要対応 #1: 409 のとき baseline 選択肢の判定で
    await r.json() を先に読み切るため, !r.ok 経路で r.json() を
    二度読みすると Fetch の仕様上常に失敗し, 文字列 detail の
    409 (例: 約定追加の「取り消した注文には約定を追加できません」)
    で理由が表示されず汎用文になる. ボディは1回だけ読み,
    読み済みの body を再利用する形を静的照合で固定する.
    """
    text = _template("history.html")
    region = _function_region(text, "postWithBaselineChoice")
    # 409 経路の body は関数スコープで宣言され (let), 内側の
    # const での再宣言 (読み切り後に参照できない形) でないこと.
    assert "let body" in region, (
        "history の postWithBaselineChoice の 409 経路の body が "
        "関数スコープで宣言されていません (!r.ok 経路で再利用できません)"
    )
    assert "const body = await r.json" not in region, (
        "history の postWithBaselineChoice に const body = await r.json "
        "の形が残っています (409 で読み切った body を !r.ok 経路で "
        "再利用できず, 文字列 detail の 409 で理由が表示されません)"
    )
    # !r.ok 経路は, 読み済み body がある場合はそれを使い,
    # 無い場合だけ r.json() を読む条件付きの形であること.
    err_start = region.find("if (!r.ok)")
    assert err_start != -1, "postWithBaselineChoice に !r.ok 経路がありません"
    err_region = region[err_start:]
    assert re.search(r"body\s*(===|!==)\s*null|body\s*\?\?", err_region), (
        "!r.ok 経路が読み済み body の有無で分岐していません "
        "(r.json() の二度読みで文字列 detail の 409 の理由が失われます)"
    )
    assert "apiFailureMessage(body" in err_region, (
        "!r.ok 経路が読み済み body を apiFailureMessage へ渡していません "
        "(文字列 detail の 409 で理由が表示されません)"
    )
