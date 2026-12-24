"""Typography type (Issue #262, prerequisite work 2).

The type is defined in DESIGN.md section 3 by meaning (document role):

- 23px: special numeric display (KPI value)
- 20px: its label (KPI label)
- 18px: headings (h1/h2/h3, levels are not separated by size; logo too)
- 17px: dialog title, count display
- 16px: body base (body)
- 14.5px: tables, buttons, tabs, dialog body
- 14px: inputs, notes, labels
- 13px: auxiliary info (table headings, tags, code, hints, row buttons)

Weights are two values only: 400 (normal) / 700 (emphasis: headings,
KPI, labels, attention, selected items). New components pick a size
from these steps.

These tests pin that app.css and the templates use no font-size or
font-weight outside the scale, that the known off-scale spots are
aligned (.side-item 15px -> 14.5px, .kpi .t 13.5px -> 13px, the
12.5px spots -> 13px, .name weight 600 -> 700), and that DESIGN.md
the front matter holds the values and section 3 records
the roles (Issue #704).
"""
import re
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
CSS = (REPO_ROOT / "web" / "app" / "static" / "app.css").read_text(
    encoding="utf-8")
TEMPLATES_DIR = REPO_ROOT / "web" / "app" / "templates"
DESIGN = (REPO_ROOT / "DESIGN.md").read_text(encoding="utf-8")

SCALE = {"23px", "20px", "18px", "17px", "16px", "14.5px", "14px", "13px"}
WEIGHTS = {"400", "700"}


def _rules():
    pairs = []
    for selector, body in re.findall(r"([^{}]+)\{([^}]*)\}", CSS):
        sel = " ".join(selector.split()).replace('"', "")
        pairs.append((sel, body))
    return pairs


def _decls(selector):
    for sel, body in _rules():
        if sel == selector:
            out = {}
            for part in body.split(";"):
                if ":" in part:
                    k, v = part.split(":", 1)
                    out[k.strip()] = v.strip()
            return out
    raise AssertionError(f"rule not found: {selector}")


def test_design_section_defines_all_steps():
    # Token values are canonical in the front matter (Issue #704);
    # section 3 ties each token to its role and carries no sizes.
    front_matter = DESIGN.split("\n---\n", 1)[0]
    for size in sorted(SCALE):
        assert size in front_matter, (
            f"DESIGN.md front matter must define {size}")
    assert '"Hiragino Sans", "Noto Sans JP", system-ui, sans-serif' \
        in front_matter
    section = DESIGN.split("## 3. タイポグラフィ", 1)[1].split("\n## ", 1)[0]
    for token in ("kpi-value", "kpi-label", "heading", "dialog-title",
                  "base", "table", "note", "small",
                  "weight-normal", "weight-emphasis"):
        assert token in section, f"section 3 must tie {token} to a role"
    for meaning in ("KPI", "見出し", "ダイアログ", "件数", "本文", "表",
                    "ボタン", "タブ", "入力", "注記", "ラベル", "補助"):
        assert meaning in section, f"section 3 must tie a token to {meaning}"
    assert "新しい部品" in section and "段階から選ぶ" in section


def test_design_has_no_off_scale_sizes():
    # No second source of truth: the catalogue and the front-matter
    # tokens in DESIGN.md must not keep the old off-scale sizes.
    assert '13.5px' not in DESIGN
    assert '12.5px' not in DESIGN


def test_css_font_sizes_stay_on_scale():
    used = set(re.findall(r"font-size:\s*([0-9.]+px)", CSS))
    assert used <= SCALE, f"off-scale font-size in app.css: {used - SCALE}"
    assert used == SCALE, f"every step should be used: missing {SCALE - used}"


def test_css_font_weights_are_two_values():
    used = set(re.findall(r"font-weight:\s*([0-9]+)", CSS))
    assert used <= WEIGHTS, f"off-scale font-weight in app.css: {used - WEIGHTS}"


def test_templates_stay_on_scale():
    for path in sorted(TEMPLATES_DIR.glob("*.html")):
        text = path.read_text(encoding="utf-8")
        sizes = set(re.findall(r"font-size:\s*([0-9.]+px)", text))
        assert sizes <= SCALE, f"{path.name}: off-scale {sizes - SCALE}"
        weights = set(re.findall(r"font-weight:\s*([0-9]+)", text))
        assert weights <= WEIGHTS, f"{path.name}: off-scale {weights - WEIGHTS}"


def test_aligned_spots():
    assert _decls(".side-item")["font-size"] == "14.5px"
    assert _decls(".kpi .t")["font-size"] == "13px"
    assert _decls(".code")["font-size"] == "13px"
    assert _decls(".tag")["font-size"] == "13px"
    assert _decls(".addform .hint")["font-size"] == "13px"
    assert _decls(".name")["font-weight"] == "700"


def test_key_roles_match_the_type():
    assert _decls("body")["font-size"] == "16px"
    assert _decls(".kpi .v")["font-size"] == "23px"
    assert _decls(".kpi .k")["font-size"] == "20px"
    assert _decls("h1, h2, h3")["font-size"] == "18px"
    assert _decls("header .logo")["font-size"] == "18px"
    assert _decls(".dlg-title")["font-size"] == "17px"
    assert _decls(".fcount")["font-size"] == "17px"
    assert _decls("table")["font-size"] == "14.5px"
    assert _decls("th")["font-size"] == "13px"
    assert _decls(".note")["font-size"] == "14px"
