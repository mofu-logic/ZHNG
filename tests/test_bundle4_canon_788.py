"""Issue #788 束4: 正典への記載と機械的な棚卸し。

- DESIGN.md第12節の旧文言「保有のみ／候補のみ」を現行表示
  「保有銘柄／購入候補」へ追随する
- 句点改行の定義をDESIGN.md（ツールチップの項）へ記載する
- 判断7件で決まった形（分類節は枠なし、グラフ幅は画面幅・
  最小1280px、フィルタの改行、インラインエラーの空表示）を
  DESIGN.mdへ記載する
- 未定義クラスの棚卸しツールは、例外（JSの目印・構造フック）を
  分けて列挙する。CIで落とす形にはしない
"""
import subprocess
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
DESIGN = (REPO_ROOT / "DESIGN.md").read_text(encoding="utf-8")


def test_design_terms_follow_current_labels():
    assert "保有のみ" not in DESIGN
    assert "候補のみ" not in DESIGN
    assert "表の「区分」は保有銘柄／購入候補／両方の別を指す" in DESIGN


def test_design_defines_sentence_breaks():
    tooltip = DESIGN.split("- **ツールチップ**：")[1].split("\n- **")[0]
    assert "句点" in tooltip
    assert "600px" in tooltip
    # 軽量なメモとセルの表示は変えないこと。
    assert "軽量" in tooltip


def test_design_defines_aligned_forms():
    # 分類節は枠なし（見出し＋インデント）。
    section = DESIGN.split("- **節のインデント**：")[1].split("\n- **")[0]
    assert "枠" in section
    # グラフ幅は画面幅に合わせ最小1280px。
    graph = DESIGN.split("## 7. グラフ")[1].split("## 8.")[0]
    assert "1280px" in graph
    # フィルタの改行位置。
    assert ".filter-break" in DESIGN
    # インラインエラーは空のとき表示しない。
    inline = DESIGN.split("- **インラインエラー**：")[1].split("\n- **")[0]
    assert "空" in inline


def test_inventory_tool_classifies_exceptions(tmp_path):
    templates = tmp_path / "web" / "app" / "templates"
    static = tmp_path / "web" / "app" / "static"
    templates.mkdir(parents=True)
    static.mkdir(parents=True)
    (templates / "page.html").write_text(
        '<div class="known mystery" style="color:red"></div>'
        '<span class="tip-right"></span>',
        encoding="utf-8")
    (static / "app.css").write_text(
        ".known { color: red; }", encoding="utf-8")
    result = subprocess.run(
        [sys.executable,
         str(REPO_ROOT / "tools" / "inventory_undefined_classes.py"),
         str(tmp_path)],
        capture_output=True, text=True, check=True)
    out = result.stdout
    assert "mystery" in out
    assert "tip-right" in out
    # 例外として分類されるものと、未分類のものが分かる形。
    assert "例外" in out
    assert "未分類" in out
    assert "インラインスタイル 1件" in out
