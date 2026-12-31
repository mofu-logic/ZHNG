"""Issue #919 結果表示の型に操作結果ダイアログ省略の例外を定義する
（ルール変更）。

設定「操作結果のダイアログを表示しない」がONのとき、成功結果
ダイアログは対象名入りのトーストに置き換える。確認・エラー・
インポート結果・フォームのダイアログは常時表示する。
"""
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def _read(*parts):
    return (ROOT.joinpath(*parts)).read_text(encoding="utf-8")


def test_design_defines_result_dialog_exception():
    design = _read("DESIGN.md")
    assert "version: 1.8" in design.split("---")[1]
    for phrase in (
        "操作結果のダイアログを表示しない",
        "ダイアログを省略してトースト",
        "操作した対象を含む",
        "失敗・エラーダイアログ、", "インポート結果、追加・編集フォームのダイアログは設定に",
        "種類を持たせ",
    ):
        assert phrase in design


def test_catalog_spec_follows_result_dialog_exception():
    catalog = _read("web", "app", "templates", "component_catalog.html")
    assert "操作結果のダイアログを表示しない" in catalog
    assert "トーストに置き換" in catalog
