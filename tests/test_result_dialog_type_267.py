"""Issue #267 PR-4: 結果表示の型への寄せ（判断4）.

仕様（期待する振る舞い）:

- 結果表示の型: 追加・削除・取消は結果ダイアログで伝える.
  編集の保存は無言でよい（Issue #267 本文の判断4, Issue #260
  のコメント「判断4：結果表示の型」が正）.
- 型から外れている配当・優待マスタの追加を型に寄せる:
  成功（201）で無言の再読み込みではなく, 他の追加と同じく
  結果ダイアログ（追加しました）を出してからその場で行を
  差し替える（#832）.
  文言は応答の銘柄コード・銘柄名から組み立てる.
- DESIGN.md 第6節に結果表示の型がある: 追加・削除・取消は
  結果ダイアログで伝える, 編集の保存は無言でよい.

流儀は tests/test_busy_indicator_267.py（テンプレート実物の
静的照合, アンカーで範囲を切り分ける）に合わせる.
"""
import re
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
TEMPLATES_DIR = REPO_ROOT / "web" / "app" / "templates"
DESIGN_MD = REPO_ROOT / "DESIGN.md"


def _template(name):
    return (TEMPLATES_DIR / name).read_text(encoding="utf-8")


def _master_add_region():
    text = _template("master.html")
    start = text.find("getElementById('master-add-form')")
    assert start != -1, "マスタ追加フォームのハンドラが見つかりません"
    end = text.find("document.addEventListener('click'", start)
    assert end != -1, "マスタ追加ハンドラの範囲を特定できません"
    return text[start:end]


def test_master_add_shows_result_dialog_on_success():
    region = _master_add_region()
    assert "201" in region, "成功（201）の分岐がありません"
    ok_at = region.find("201")
    dialog_at = region.find("showDialog({", ok_at)
    assert dialog_at != -1, (
        "マスタの追加が成功時に結果ダイアログを出していません"
        "（無言の再読み込みのままです）"
    )
    assert "追加しました" in region[ok_at:], (
        "結果ダイアログの文言（追加しました）がありません"
    )
    # The wording is built from the response values.
    assert ".code" in region[ok_at:], "結果文言に応答の銘柄コードを使っていません"
    assert ".name" in region[ok_at:], "結果文言に応答の銘柄名を使っていません"
    # The dialog comes before the in-place refresh (#832).
    refresh_at = region.find("refreshRows()", ok_at)
    assert refresh_at != -1 and dialog_at < refresh_at, (
        "結果ダイアログが行の差し替えより前にありません"
    )
    assert "location.reload()" not in region


def test_master_add_failure_dialog_stays():
    region = _master_add_region()
    assert "追加できませんでした" in region, (
        "失敗時のダイアログ（追加できませんでした）が無くなっています"
    )


def _design_result_entry():
    design = DESIGN_MD.read_text(encoding="utf-8")
    m = re.search(r"\*\*結果表示[^\n]*\*\*", design)
    assert m, (
        "DESIGN.md 第6節の部品目録に「結果表示」の型が"
        "定義されていません"
    )
    return design[m.start():m.start() + 700]


def test_design_catalog_defines_result_dialog_type():
    entry = _design_result_entry()
    assert "結果ダイアログ" in entry, (
        "目録の定義に結果ダイアログで伝える旨が書かれていません"
    )
    for word in ("追加", "削除", "取消"):
        assert word in entry, (
            f"目録の定義に対象操作（{word}）が書かれていません"
        )
    assert "編集" in entry and "無言" in entry, (
        "目録の定義に, 編集の保存は無言でよい旨が書かれていません"
    )
