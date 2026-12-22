"""Issue #653: 投資信託CSV取り込みダイアログの説明文を短くする。

仕様:
- 説明文は「どういうときに使うか」「実行すると何が起こるか」が
  分かる短い文にする。
- 「マネックスのCSV（Shift_JIS）なら…」以降は画面に出さない。
  マネックスへの対応付け自体は仕様として画面仕様に残す。
- 振る舞いの変更はしない（文言のみ）。
"""

import re
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent


def _import_note():
    html = (REPO_ROOT / "web" / "app" / "templates"
            / "_investment_trusts_section.html").read_text(
                encoding="utf-8")
    dialog = re.search(
        r"id=\"trust-import-dialog\".*?</dialog>", html, re.S)
    assert dialog, "投資信託のインポートダイアログが見つからない"
    note = re.search(
        r"<div class=\"note\">(.*?)</div>", dialog.group(0), re.S)
    assert note, "インポートダイアログの説明文が見つからない"
    return note.group(1).strip()


def test_import_note_is_short_and_explains_use_and_result():
    note = _import_note()
    # どういうときに使うか
    assert "まとめて登録・更新するとき" in note
    # 列の指定方法
    assert "列番号（左から1）かヘッダ名" in note
    # 実行すると何が起こるか
    assert "上書き更新" in note
    assert "列を指定しなかった項目は既存の値を保ちます" in note
    # 短い文であること（従来は約450字）
    assert len(note) <= 160, f"説明文が長すぎる: {len(note)}字"


def test_import_note_has_no_monex_mapping():
    note = _import_note()
    assert "マネックス" not in note
    assert "Shift_JIS" not in note
    assert "分配金はCSVに無い" not in note


def test_screen_spec_keeps_monex_mapping_off_screen():
    spec = (REPO_ROOT / "docs" / "screens"
            / "holdings.md").read_text(encoding="utf-8")
    # 対応付けの事実自体は仕様として残る
    assert "マネックスのCSV（Shift_JIS）への対応付け" in spec
    # ただし画面の説明文には出さないことが明記されている
    assert "対応付けの詳細は画面に出さない" in spec
