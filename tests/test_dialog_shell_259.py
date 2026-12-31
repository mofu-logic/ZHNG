"""Issue #259 作業単位2: フォーム用ダイアログの共通化と Esc 対応.

仕様の正は Issue #259 本文の作業単位2と DESIGN.md 第6節の
ダイアログの型 (「Esc と背面クリックで閉じる」):

- フォーム用ダイアログの殻 (開閉・Esc・背面クリック) を共通部品
  として DESIGN.md の部品目録に定義する.
- 殻は base.html の共通スクリプトへ集約し, 画面側に開閉コードの
  複製を残さない.
- 殻の名前は base.html の既存の共通部品 (showDialog /
  buildPolicyChecks 等) に倣い, 次の2つとする:
  - openFormDialog(dialog): ネイティブ <dialog> を showModal()
    で開く
  - closeFormDialog(dialog): ダイアログを閉じる (動的生成
    ダイアログは取り除く)
- Esc / 背面クリックはブラウザ標準 (cancel イベントと
  closedby="any") に任せ, 殻は cancel を取消として扱う配線と,
  closedby 未対応ブラウザ向けの背面クリックのフォールバック
  だけを持つ. 最前面だけが閉じるのはトップレイヤーの標準
  動作による (ダイアログの上にもう1つ開く場合に, 下の
  ダイアログまで一緒に閉じない).
- ネイティブ <dialog> への移行は #441 で全画面完了した.

移行対象 (追加・編集フォームを持つダイアログ, 全13件):
- dashboard.html (保有株一覧): 保有株の追加 / インポート
  (HTML 直書き) ※ 実績に合わせると判断の編集は 2026-12-08 の
  操作整理で銘柄詳細画面へ集約され、一覧からは除去された
  ※ 保有状態の訂正は Issue #75 の導線移設で銘柄詳細画面の画面内
  フォームへ移り、ダイアログではなくなったため対象から外れた。
- orders.html (取引履歴): 購入追加 / 売却追加 / 約定追加 /
  訂正 / 株式イベント追加 (HTML 直書き. 従来 wireDialog 等で
  画面内に複製されていた開閉も殻へ寄せる)
- candidates.html (購入候補): 編集 (動的生成)
- master.html (配当・優待マスタ): 編集 (動的生成)
- benefit_memos.html (優待メモ): 編集 (動的生成)
- settings.html (設定): 証券会社の名称変更 (動的生成)

対象外 (フォーム入力を持たないため, この PR では殻へ寄せない.
判断は結果ファイルに記録した):
- orders.html の基点選択 (選択肢ボタンのみの選択ダイアログ)
- orders.html の株式イベント削除 (確認・プレビューダイアログ)
- dashboard.html の保有イベント履歴 (参照専用の一覧ダイアログ.
  Issue #75 の導線移設で銘柄詳細画面へ役割が移り、ダイアログ
  ごと除去されたため、現行では存在しない)
メッセージ用ダイアログ showDialog は共通化済みで対象外.

複製除去チェック (test_migrated_template_has_no_duplicated_
open_close_code) の対象は, 上記の移行対象のコード範囲だけに
限定する. 対象外2件 (基点選択 / 株式イベント削除) は同じ開閉
パターンを自身で使っており, この PR では殻へ寄せないため,
ファイル全体を対象にすると対象外のコードで構造的に合格できなく
なる. 範囲の切り分けは下記
MIGRATED_REGION_ANCHORS のとおり, ダイアログごとの overlay の
id (getElementById の引数) と関数名を起点とする機械的な方法で行い,
対象範囲内では従来と同じパターンを従来と同じ厳しさで禁止する.
"""
import re
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent
TEMPLATES_DIR = REPO_ROOT / "web" / "app" / "templates"
DESIGN_MD = REPO_ROOT / "DESIGN.md"

MIGRATED_TEMPLATES = [
    "dashboard.html",
    "orders.html",
    "candidates.html",
    "_benefit_editor.html",
    "benefit_memos.html",
    "settings.html",
]


def _template(name):
    return (TEMPLATES_DIR / name).read_text(encoding="utf-8")


def _base():
    return _template("base.html")


def _shell_region():
    """base.html の殻の定義域 (openFormDialog から次の共通部品まで)."""
    base = _base()
    start = base.find("function wireNativeDialog")
    if start == -1:
        start = base.find("function openFormDialog")
    assert start != -1, (
        "base.html の共通スクリプトに openFormDialog がありません"
        "(フォーム用ダイアログの殻が集約されていません)"
    )
    end = base.find("// Tooltips:", start)
    assert end != -1, "base.html の共通スクリプトの区切りが読めません"
    return base[start:end]


# ------------------------------------------------------- DESIGN.md の目録

def test_design_catalog_defines_form_dialog_shell():
    design = DESIGN_MD.read_text(encoding="utf-8")
    start = design.find("**フォーム用ダイアログ**")
    assert start != -1, (
        "DESIGN.md 第6節の部品目録に「フォーム用ダイアログ」が"
        "共通部品として定義されていません"
    )
    entry = design[start:start + 700]
    assert "殻" in entry, "目録の定義に「殻」の説明がありません"
    assert "base.html" in entry, (
        "目録の定義に殻の置き場所 (base.html の共通スクリプト) "
        "が書かれていません"
    )
    assert "Esc" in entry and "背面クリック" in entry, (
        "目録の定義に Esc と背面クリックで閉じることが"
        "書かれていません"
    )


def test_design_catalog_says_no_page_side_duplication():
    design = DESIGN_MD.read_text(encoding="utf-8")
    start = design.find("**フォーム用ダイアログ**")
    assert start != -1, (
        "DESIGN.md 第6節の部品目録に「フォーム用ダイアログ」が"
        "定義されていません"
    )
    entry = design[start:start + 700]
    assert "複製しない" in entry or "画面側に" in entry and "置かない" in entry, (
        "目録の定義に, 開閉コードを画面側に複製しないことが"
        "書かれていません (方針チェックボックスの定義と同じ形)"
    )


# ------------------------------------------------- base.html の殻の集約

def test_base_defines_open_and_close_form_dialog():
    base = _base()
    assert "function openFormDialog(" in base, (
        "base.html に openFormDialog(dialog) がありません"
    )
    assert "function closeFormDialog(" in base, (
        "base.html に closeFormDialog(dialog) がありません"
    )



def test_shell_opens_and_closes_native_dialog():
    region = _shell_region()
    assert "showModal()" in region, (
        "openFormDialog が showModal() で開いていません"
    )
    assert ".close()" in region, (
        "closeFormDialog が dialog を閉じていません"
    )


def test_shell_esc_is_cancel_event():
    region = _shell_region()
    # Esc はネイティブ dialog の cancel イベントで受け, 取消
    # として扱う (自作 keydown ハンドラは持たない)。
    assert "addEventListener('cancel'" in region or \
        'addEventListener("cancel"' in region, (
        "殻が cancel イベントで Esc を受けていません"
    )
    assert "_formDialogCancel" in region, (
        "cancel のときに取消の約束 (_formDialogCancel) を"
        "呼んでいません"
    )


def test_shell_backdrop_click_closes():
    region = _shell_region()
    assert "closedby" in region, (
        "背面クリックで閉じる closedby が殻にありません"
    )
    assert "addEventListener('click'" in region or \
        'addEventListener("click"' in region, (
        "closedby 未対応ブラウザ向けの背面クリックの"
        "フォールバックが殻にありません"
    )
    assert "closeFormDialogAsCancel" in region, (
        "背面クリックのときに取消として閉じていません"
    )


def test_shell_has_no_legacy_overlay():
    region = _shell_region()
    assert "dlg-overlay" not in region, (
        "殻に手作り overlay の経路が残っています"
    )
    assert "classList.add('show')" not in region, (
        "殻に .show の付け外しが残っています"
    )


# ------------------------------------------- 各画面の移行と複製の除去

# 画面側に残してはいけない開閉コードの複製パターン.
DUPLICATION_PATTERNS = [
    # .show の付け外しは殻だけが行う.
    re.compile(r"classList\.add\('show'\)"),
    re.compile(r"classList\.remove\('show'\)"),
    # 背面クリックの個別配線.
    re.compile(r"addEventListener\('click',\s*\(e\)\s*=>\s*"
               r"\{\s*if\s*\(e\.target\s*==="),
    # 閉じた後の後片付け (非表示化 / 要素の除去) の個別実装.
    re.compile(r"setTimeout\(\(\)\s*=>\s*\{?\s*\w*[Oo]verlay\w*\."),
    # Esc の個別実装 (ネイティブ dialog の cancel に一本化する).
    re.compile(r"Escape"),
]


@pytest.mark.parametrize("name", MIGRATED_TEMPLATES)
def test_migrated_template_uses_shared_shell(name):
    text = _template(name)
    assert "openFormDialog" in text, (
        f"{name} が共通の殻 openFormDialog を使っていません"
    )
    assert "closeFormDialog" in text, (
        f"{name} が共通の殻 closeFormDialog を使っていません"
    )


# ---------------------------------------------------
# 複製除去チェックの対象範囲 (移行対象14件のみ)
#
# 各テンプレートについて, ダイアログごとの起点 (overlay の id を
# 引く getElementById, またはダイアログを開く関数名) を文書順に
# 並べ, 起点から次の起点までをそのダイアログのコード範囲とする.
# 移行対象の範囲だけを連結してチェックし, 対象外3件の範囲は
# 除外する.
#
MIGRATED_REGION_ANCHORS = {
    "dashboard.html": [
        ("document.getElementById('holding-add-dialog')", True),
        ("document.getElementById('holding-import-dialog')", True),
    ],
    "orders.html": [
        ("document.getElementById('baseline-choice-dialog')", False),
        ("document.getElementById('exec-add-dialog')", True),
        ("document.getElementById('correct-dialog')", True),
        ("function wireDialog", True),
        ("document.getElementById('stock-event-delete-dialog')", False),
    ],
}

# 動的生成の移行対象 (関数名 -> その関数の定義域が対象範囲).
DYNAMIC_EDITOR_FUNCS = {
    "candidates.html": ["openCandidateEditor"],
    "_benefit_editor.html": ["openBenefitEditor"],
    "benefit_memos.html": ["openMemoEditor"],
    "settings.html": ["openBrokerRenameDialog"],
}


def _function_region(text, func_name):
    """関数の定義域 (次の function / document. まで, 無ければ末尾)."""
    start = text.find(f"function {func_name}")
    assert start != -1, f"{func_name} の定義が見つかりません"
    nxt = text.find("\n  function ", start + 1)
    nxt2 = text.find("\n  document.", start + 1)
    ends = [pos for pos in (nxt, nxt2) if pos != -1]
    return text[start:min(ends) if ends else len(text)]


def _migrated_regions(name):
    """移行対象14件のうち, その画面分のコード範囲だけを返す."""
    text = _template(name)
    if name in DYNAMIC_EDITOR_FUNCS:
        return [
            _function_region(text, func_name)
            for func_name in DYNAMIC_EDITOR_FUNCS[name]
        ]
    anchors = MIGRATED_REGION_ANCHORS[name]
    positions = []
    for marker, is_migrated in anchors:
        pos = text.find(marker)
        assert pos != -1, (
            f"{name} で範囲の起点 {marker!r} が見つかりません "
            "(ダイアログのコード範囲を特定できません)"
        )
        positions.append((pos, is_migrated))
    assert positions == sorted(positions), (
        f"{name} のダイアログのコード範囲の起点が文書順に並んでいません"
    )
    regions = []
    for idx, (pos, is_migrated) in enumerate(positions):
        if not is_migrated:
            continue
        end = positions[idx + 1][0] if idx + 1 < len(positions) else len(text)
        regions.append(text[pos:end])
    return regions


@pytest.mark.parametrize("name", MIGRATED_TEMPLATES)
def test_migrated_template_has_no_duplicated_open_close_code(name):
    regions = _migrated_regions(name)
    assert regions, f"{name} に移行対象ダイアログのコード範囲がありません"
    text = "\n".join(regions)
    assert text.strip(), f"{name} の移行対象のコード範囲が空です"
    for pattern in DUPLICATION_PATTERNS:
        m = pattern.search(text)
        assert not m, (
            f"{name} の移行対象ダイアログの範囲に開閉コードの複製が "
            f"残っています: {m.group(0)!r} (殻は base.html の "
            "openFormDialog / closeFormDialog に集約すること)"
        )


def test_dashboard_static_dialogs_kept_and_use_shell():
    text = _template("dashboard.html")
    for overlay_id in (
        "holding-add-dialog",
        "holding-import-dialog",
    ):
        assert f'id="{overlay_id}"' in text, (
            f"dashboard.html から #{overlay_id} が無くなっています"
        )
    assert "openFormDialog" in text and "closeFormDialog" in text


def test_history_static_form_dialogs_kept_and_use_shell():
    text = _template("orders.html")
    for overlay_id in (
        "buy-add-dialog",
        "sell-add-dialog",
        "exec-add-dialog",
        "correct-dialog",
        "stock-event-add-dialog",
    ):
        assert f'id="{overlay_id}"' in text, (
            f"orders.html から #{overlay_id} が無くなっています"
        )
    assert "openFormDialog" in text and "closeFormDialog" in text
    # 画面内の汎用配線 wireDialog も殻へ寄せ, 独自の開閉を
    # 持たないこと.
    start = text.find("function wireDialog")
    if start != -1:
        body = text[start:start + 900]
        assert "openFormDialog" in body, (
            "orders.html の wireDialog が殻を使わず独自に"
            "開閉しています"
        )


@pytest.mark.parametrize("template_name,func_name", [
    ("candidates.html", "openCandidateEditor"),
    ("_benefit_editor.html", "openBenefitEditor"),
    ("benefit_memos.html", "openMemoEditor"),
    ("settings.html", "openBrokerRenameDialog"),
])
def test_dynamic_editor_opens_through_shell(template_name, func_name):
    text = _template(template_name)
    start = text.find(f"function {func_name}")
    assert start != -1, f"{template_name} に {func_name} がありません"
    # その編集ダイアログの定義域 (次の function まで, 無ければ
    # 末尾まで) で殻を使って開くこと.
    nxt = text.find("\n  function ", start + 1)
    nxt2 = text.find("\n  document.", start + 1)
    ends = [pos for pos in (nxt, nxt2) if pos != -1]
    body = text[start:min(ends) if ends else len(text)]
    assert "openFormDialog" in body, (
        f"{template_name} の {func_name} が殻 openFormDialog で"
        "開いていません"
    )
    assert "closeFormDialog" in body, (
        f"{template_name} の {func_name} が殻 closeFormDialog で"
        "閉じていません"
    )
