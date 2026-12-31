"""インラインスタイルの一括寄せ（Issue #788 判断1）。

既存のデザイン定義（DESIGN.mdの型・トークン、部品目録・見本）に
寄せ、テンプレートの style 属性は例外だけに残す。

例外（決めたもの）:
- 部品見本の色見本（トークンそのものを色で示す見本。各トークンで
  色が違うため、クラス化するとトークン一覧の複写になる）
- 保有銘柄一覧のKPI列数（--kpi-columns。設定値で決まるデータ駆動の値）
"""
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
TEMPLATES = ROOT / "web" / "app" / "templates"
CSS = (ROOT / "web" / "app" / "static" / "app.css").read_text(encoding="utf-8")

STYLE_ATTR = re.compile(r'style="([^"]*)"')


def _inline_styles():
    found = {}
    for path in sorted(TEMPLATES.glob("*.html")):
        styles = STYLE_ATTR.findall(path.read_text(encoding="utf-8"))
        if styles:
            found[path.name] = styles
    return found


def test_inline_styles_only_exceptions_remain():
    found = _inline_styles()
    # 例外以外が残っていないこと
    assert set(found) <= {"component_catalog.html", "dashboard.html"}, found
    for style in found.get("component_catalog.html", []):
        assert style.startswith("background:var(--color-"), style
    assert found.get("dashboard.html") == ["--kpi-columns: {{ kpi_columns }}"]


def test_aligned_classes_are_defined():
    for name in [
        "stack-form", "is-hidden", "choice-label", "choice-row",
        "row-actions", "raw-text", "chart-scroll", "chart-box",
        "action-row", "dlg-wide", "kv-head", "input-num", "w-full",
        "mt-8", "mt-10", "mt-12", "mt-14", "mb-10", "ml-10", "my-8",
        "maxw-640",
    ]:
        assert re.search(rf"\.{re.escape(name)}\b", CSS), name


def test_hidden_elements_show_with_explicit_display():
    # 初期非表示は .is-hidden（クラス）で持ち、JSで出すときは
    # style.display='' ではクラスが残って出ないため、明示値で出す。
    for name in ["settings.html", "ai_screening.html", "stock_detail.html",
                 "_benefit_editor.html", "orders.html", "dashboard.html"]:
        text = (TEMPLATES / name).read_text(encoding="utf-8")
        assert "style.display = ''" not in text, name
        assert not re.search(r"style\.display\s*=[^;]*\?\s*''", text), name
