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
