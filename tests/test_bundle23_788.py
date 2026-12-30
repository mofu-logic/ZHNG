"""Issue #788 束2（複合パターン）・束3（本文とグラフ）の型定義。

目録（DESIGN.md 第6節）と部品見本（/component-catalog）は
節立て・並び・名称を一致させる。変種は共通部品化＋パラメータ
分岐、意味・振る舞いが違うものは分けて切り分けを明記する。
データ更新画面の失敗状態は状態表示として分け、インライン
エラーへ寄せない（ろじさん決定）。
"""
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
ITEMS = [
    "項目・値表", "分類節と項目行", "即時保存フォーム", "主アクション行",
    "行操作セル", "選択肢グループ", "実行操作行",
    "グラフ", "AI回答本文", "生テキスト表示", "状態・符号表示",
]


def test_design_catalog_items_match_in_order():
    design = (ROOT / "DESIGN.md").read_text(encoding="utf-8")
    catalog = (ROOT / "web" / "app" / "templates"
               / "component_catalog.html").read_text(encoding="utf-8")
    design_pos = [design.index(f"- **{item}**") for item in ITEMS]
    assert design_pos == sorted(design_pos), design_pos
    catalog_pos = [catalog.index(f"<h2>{item}</h2>") for item in ITEMS]
    assert catalog_pos == sorted(catalog_pos), catalog_pos


def test_state_display_split_from_inline_error():
    design = (ROOT / "DESIGN.md").read_text(encoding="utf-8")
    assert "状態表示とインラインエラーは分ける" in design
    assert "データ更新画面" in design


def test_design_version_bumped():
    design = (ROOT / "DESIGN.md").read_text(encoding="utf-8")
    assert "version: 0.8" in design.split("---")[1]
