"""Issue #267 PR-6: 「到達」タグと見出し行の型への寄せ（判断8）.

仕様（期待する振る舞い）:

- 「到達」タグはタグ部品の注意喚起バリエーション（amber）
  に寄せ, インライン style の赤色直指定はやめる
  （Issue #267 本文の判断8, Issue #260 のコメント
  「判断8：『到達』タグの強調」が正）. 注意喚起の色は
  DESIGN.md の型どおり attention（amber）で, 赤は数値の
  符号専用.
- あわせて, インラインの直指定を可能な限り減らす方針
  （判断8 の一般方針）として, 4画面（優待メモ／購入候補／
  データ更新／配当・優待マスタ）に複製されている見出し行
  （flex の div＋h2＋ヘルプ）を共通クラス .pagehead に
  集約する.
- DESIGN.md 第6節のタグの項に注意喚起バリエーションを
  定義する.

流儀は tests/test_delete_flow_267.py（静的照合＋描画確認）
に合わせる.
"""
import re
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
TEMPLATES_DIR = REPO_ROOT / "web" / "app" / "templates"
APP_CSS = REPO_ROOT / "web" / "app" / "static" / "app.css"
DESIGN_MD = REPO_ROOT / "DESIGN.md"

PAGEHEAD_TEMPLATES = [
    "benefit_memos.html",
    "candidates.html",
    "data.html",
    "master.html",
]


def test_tag_attention_variant_defined():
    css = APP_CSS.read_text(encoding="utf-8")
    m = re.search(r"\.tag\.attention\s*\{([^}]*)\}", css)
    assert m, "app.css に .tag.attention（注意喚起バリエーション）がありません"
    body = m.group(1)
    assert "var(--color-attention)" in body, (
        "タグの注意喚起バリエーションが attention 色を使っていません"
    )


def test_reached_tag_uses_attention_variant():
    rows = (TEMPLATES_DIR / "candidates_rows.html").read_text(encoding="utf-8")
    assert 'class="tag attention"' in rows, (
        "「到達」タグがタグ部品の注意喚起バリエーションになっていません"
    )
    assert "#c62f3b" not in rows, (
        "「到達」タグに赤色のインライン直指定が残っています"
    )


def test_pagehead_class_defined_and_used():
    css = APP_CSS.read_text(encoding="utf-8")
    assert re.search(r"\.pagehead\s*\{", css), (
        "app.css に見出し行の共通クラス .pagehead がありません"
    )
    for name in PAGEHEAD_TEMPLATES:
        text = (TEMPLATES_DIR / name).read_text(encoding="utf-8")
        assert 'class="pagehead"' in text, (
            f"{name} の見出し行が .pagehead に集約されていません"
        )
        assert "display:flex; align-items:center; gap:10px" not in text, (
            f"{name} の見出し行にインラインの flex 直指定が残っています"
        )


def test_design_catalog_defines_tag_attention_variant():
    design = DESIGN_MD.read_text(encoding="utf-8")
    m = re.search(r"- \*\*タグ\*\*：", design)
    assert m, "DESIGN.md 第6節にタグの項がありません"
    entry = design[m.start():m.start() + 400]
    assert "attention" in entry or "注意喚起" in entry, (
        "タグの項に注意喚起バリエーションの定義がありません"
    )


def test_rendered_pages_use_pagehead(client, db):
    from conftest import seed_settings

    seed_settings(db)
    for path in ("/benefit-memos", "/candidates", "/data", "/master"):
        r = client.get(path)
        assert r.status_code == 200, (path, r.status_code)
        assert 'class="pagehead"' in r.text, (
            f"{path} の描画に見出し行の .pagehead がありません"
        )
