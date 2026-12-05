"""Issue #259 作業単位2: フォーム用ダイアログの共通化と Esc 対応.

仕様の正は Issue #259 本文の作業単位2と DESIGN.md 第6節の
ダイアログの型 (「Esc と背面クリックで閉じる」):

- フォーム用ダイアログの殻 (開閉・Esc・背面クリック) を共通部品
  として DESIGN.md の部品目録に定義する.
- 殻は base.html の共通スクリプトへ集約し, 画面側に開閉コードの
  複製を残さない.
- 殻の名前は base.html の既存の共通部品 (showDialog /
  buildPolicyChecks 等) に倣い, 次の2つとする:
  - openFormDialog(overlay): ダイアログを開く (.show を付ける.
    静的 overlay の display 切替も殻側で行う)
  - closeFormDialog(overlay): ダイアログを閉じる (.show を外し,
    静的 overlay は隠し, 動的生成 overlay は取り除く)
- base.html の共通スクリプトは content ブロックより後 (末尾) で
  定義されるため, ページ側スクリプトのトップレベルからは呼べ
  ない. そのため Esc と背面クリックは, 殻側が document への
  イベント委譲 (addEventListener) で受け, 動的に生成された
  ダイアログや, 開いた後に作られたダイアログでも効く形にする.
  ページ側は openFormDialog / closeFormDialog をイベント
  ハンドラの中からのみ呼ぶ.
- Esc / 背面クリックで閉じる対象は, 開いているフォーム用
  ダイアログのうち最前面 (最後に開いたもの) 1つだけとする
  (保有状態の訂正のようにダイアログの上にもう1つ開く場合に,
  下のダイアログまで一緒に閉じないため).

移行対象 (追加・編集フォームを持つダイアログ, 全14件):
- dashboard.html (保有株一覧): 保有株の追加 / 実績に合わせる /
  インポート (HTML 直書き), 判断の編集 / 保有状態の訂正
  (createElement で動的生成)
- history.html (取引履歴): 購入追加 / 売却追加 / 約定追加 /
  訂正 / 株式イベント追加 (HTML 直書き. 従来 wireDialog 等で
  画面内に複製されていた開閉も殻へ寄せる)
- candidates.html (購入候補): 編集 (動的生成)
- master.html (配当・優待マスタ): 編集 (動的生成)
- benefit_memos.html (優待メモ): 編集 (動的生成)
- settings.html (設定): 証券会社の名称変更 (動的生成)

対象外 (フォーム入力を持たないため, この PR では殻へ寄せない.
判断は結果ファイルに記録した):
- history.html の基点選択 (選択肢ボタンのみの選択ダイアログ)
- history.html の株式イベント削除 (確認・プレビューダイアログ)
- dashboard.html の保有イベント履歴 (参照専用の⼀覧ダイアログ.
  その中から開く保有状態の訂正は対象に含む)
メッセージ用ダイアログ showDialog は共通化済みで対象外.

複製除去チェック (test_migrated_template_has_no_duplicated_
open_close_code) の対象は, 上記の移行対象14件のコード範囲だけに
限定する. 対象外3件 (基点選択 / 株式イベント削除 /
保有イベント履歴) は同じ開閉パターンを自身で使っており, この PR
では殻へ寄せないため, ファイル全体を対象にすると対象外のコードで
構造的に合格できなくなる. 範囲の切り分けは下記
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
    "history.html",
    "candidates.html",
    "master.html",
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
    start = base.find("function openFormDialog")
    assert start != -1, (
        "base.html の共通スクリプトに openFormDialog がありません"
        "(フォーム用ダイアログの殻が集約されていません)"
    )
    end = base.find("// Hover tooltip", start)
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
        "base.html に openFormDialog(overlay) がありません"
    )
    assert "function closeFormDialog(" in base, (
        "base.html に closeFormDialog(overlay) がありません"
    )


def test_shell_open_and_close_toggle_show_class():
    region = _shell_region()
    assert "classList.add('show')" in region or \
        'classList.add("show")' in region, (
        "openFormDialog が .show を付けて開いていません"
    )
    assert "classList.remove('show')" in region or \
        'classList.remove("show")' in region, (
        "closeFormDialog が .show を外して閉じていません"
    )


def test_shell_esc_closes_via_document_delegation():
    region = _shell_region()
    # ページ側のトップレベルから共通関数を呼べない制約と矛盾
    # しないよう, Esc は document への委譲で受けること.
    assert re.search(r"document\.addEventListener\('keydown'", region) or \
        re.search(r'document\.addEventListener\("keydown"', region), (
        "殻が document の keydown 委譲で Esc を受けていません"
    )
    assert "Escape" in region, "殻に Escape キーの判定がありません"
    assert "closeFormDialog" in region[region.find("Escape"):], (
        "Escape のときに closeFormDialog で閉じていません"
    )


def test_shell_backdrop_click_closes_via_delegation_or_open():
    region = _shell_region()
    assert "addEventListener('click'" in region or \
        'addEventListener("click"' in region, (
        "殻に背面クリックのリスナがありません"
    )
    assert re.search(r"\.target\s*===\s*\w*[Oo]verlay", region) or \
        "classList.contains('dlg-overlay')" in region or \
        'classList.contains("dlg-overlay")' in region, (
        "背面クリックの判定 (クリック対象が overlay 自体である"
        "こと) が殻にありません"
    )
    assert "closeFormDialog" in region, (
        "背面クリックのときに closeFormDialog で閉じていません"
    )


def test_shell_esc_targets_only_topmost_open_dialog():
    region = _shell_region()
    keydown_at = region.find("keydown")
    assert keydown_at != -1, "殻に keydown リスナがありません"
    handler = region[keydown_at:]
    assert "dlg-overlay" in handler, (
        "Esc の対象を開いているフォーム用ダイアログ "
        "(.dlg-overlay) から選んでいません"
    )
    # 最前面 (最後に開いたもの) だけを閉じる: 開いている
    # overlay の集合から最後の1つを取る形であること.
    assert re.search(r"\[\s*\w+\.length\s*-\s*1\s*\]|\.at\(-1\)|\.pop\(\)", handler), (
        "Esc が最前面のダイアログ1つだけを閉じる形に"
        "なっていません (開いているものを全て閉じると, "
        "ダイアログの上に開いた訂正ダイアログで下まで閉じます)"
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
    # Esc の個別実装 (殻の委譲に一本化する).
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
# dashboard.html の「保有状態の訂正」(openBaselineCorrection) は
# 対象外の「保有イベント履歴」(openHoldingHistory) の中に
# 入れ子で定義されるため, 履歴本体の起点
# (その直後の overlay 生成) を別に置いて範囲を分ける.
MIGRATED_REGION_ANCHORS = {
    "dashboard.html": [
        ("document.getElementById('holding-add-overlay')", True),
        ("document.getElementById('holding-align-overlay')", True),
        ("document.getElementById('holding-import-overlay')", True),
        ("function openHoldingHistory", False),
        ("function openBaselineCorrection", True),
        ("\n      const overlay = document.createElement('div');", False),
        ("function openJudgmentEditor", True),
    ],
    "history.html": [
        ("document.getElementById('baseline-choice-overlay')", False),
        ("document.getElementById('exec-add-overlay')", True),
        ("document.getElementById('correct-overlay')", True),
        ("function wireDialog", True),
        ("document.getElementById('stock-event-delete-overlay')", False),
    ],
}

# 動的生成の移行対象 (関数名 -> その関数の定義域が対象範囲).
DYNAMIC_EDITOR_FUNCS = {
    "candidates.html": ["openCandidateEditor"],
    "master.html": ["openBenefitEditor"],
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
        "holding-add-overlay",
        "holding-align-overlay",
        "holding-import-overlay",
    ):
        assert f'id="{overlay_id}"' in text, (
            f"dashboard.html から #{overlay_id} が無くなっています"
        )
    assert "openFormDialog" in text and "closeFormDialog" in text


def test_history_static_form_dialogs_kept_and_use_shell():
    text = _template("history.html")
    for overlay_id in (
        "buy-add-overlay",
        "sell-add-overlay",
        "exec-add-overlay",
        "correct-overlay",
        "stock-event-add-overlay",
    ):
        assert f'id="{overlay_id}"' in text, (
            f"history.html から #{overlay_id} が無くなっています"
        )
    assert "openFormDialog" in text and "closeFormDialog" in text
    # 画面内の汎用配線 wireDialog も殻へ寄せ, 独自の開閉を
    # 持たないこと.
    start = text.find("function wireDialog")
    if start != -1:
        body = text[start:start + 900]
        assert "openFormDialog" in body, (
            "history.html の wireDialog が殻を使わず独自に"
            "開閉しています"
        )


@pytest.mark.parametrize("template_name,func_name", [
    ("dashboard.html", "openJudgmentEditor"),
    ("dashboard.html", "openBaselineCorrection"),
    ("candidates.html", "openCandidateEditor"),
    ("master.html", "openBenefitEditor"),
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
