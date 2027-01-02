"""Spacing scale alignment (Issue #724, parent #692).

DESIGN.md section 4 makes ``spacing.scale`` the basic unit for
spacing and says not to add values outside it. Every off-scale
margin / padding / gap value is moved down to the next smaller
step (the decided direction: less spacing, never more):

    32px -> 20px, 22px -> 20px, 16px -> 14px, 9px -> 8px,
    7px -> 6px, 5px -> 2px, 4px -> 2px, 3px -> 2px

1px sits below the smallest step (2px); raising it to 2px would
contradict the "less spacing" decision, so it becomes 0px (no
spacing, already an allowed value) instead of staying off-scale.

This covers the DESIGN.md front-matter tokens (``page-bottom``,
``cell``), the values the DESIGN.md body itself specifies (row
buttons, section indent, switch inset), app.css, and inline /
JS-assigned spacing in templates.
"""
import re
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
DESIGN = (REPO_ROOT / "DESIGN.md").read_text(encoding="utf-8")
CSS = (REPO_ROOT / "web" / "app" / "static" / "app.css").read_text(
    encoding="utf-8")
SCALE = {0, 2, 6, 8, 10, 12, 14, 20}

_SPACING_DECL = re.compile(
    r"(?<![\w-])(margin|padding|gap|row-gap|column-gap)"
    r"(?:-[a-z]+)?\s*:\s*([^;\"}]+)")
_JS_SPACING = re.compile(
    r"style\.(?:margin|padding|gap)[A-Za-z]*\s*=\s*'([^']+)'")


def _off_scale(text):
    """(declaration, value) pairs whose px value is off the scale."""
    found = []
    for pattern in (_SPACING_DECL, _JS_SPACING):
        for m in pattern.finditer(text):
            for value in re.findall(r"(-?\d+)px", m.group(0)):
                if int(value) not in SCALE:
                    found.append((m.group(0).strip(), int(value)))
    return found


def test_scale_and_named_tokens_are_on_scale():
    front = DESIGN.split("\n---\n", 1)[0]
    assert "scale: [2px, 6px, 8px, 10px, 12px, 14px, 20px]" in front
    # Named spacing tokens moved down to the smaller step.
    assert "page-bottom: 20px" in front
    assert 'cell: "6px 6px"' in front
    spacing = front.split("\nspacing:\n", 1)[1].split("\nshadows:", 1)[0]
    for line in spacing.splitlines():
        key = line.strip().split(":", 1)[0]
        if key in ("scale", "header-height", "sidebar-width",
                   "sidebar-collapsed-width", "sidebar-breakpoint",
                   "kpi-min-width", "kpi-columns-min-width",
                   "name-column-min-width",
                   "filter-height", "filter-input-height",
                   "filter-range-input-height", "choice-size", "filter-choice-size",
                   "control-height", "control-height-small"):
            continue  # layout dimensions, not spacing steps
        for value in re.findall(r"(-?\d+)px", line):
            assert int(value) in SCALE, line


def test_app_css_spacing_is_on_scale():
    assert _off_scale(CSS) == []


def test_template_spacing_is_on_scale():
    offenders = {}
    for path in sorted(
            (REPO_ROOT / "web" / "app" / "templates").rglob("*.html")):
        found = _off_scale(path.read_text(encoding="utf-8"))
        if found:
            offenders[str(path.relative_to(REPO_ROOT))] = found
    assert offenders == {}


def test_design_body_specified_values_moved_down():
    body = DESIGN.split("\n---\n", 1)[1]
    # Row buttons: 3px 9px -> 2px 8px.
    assert "padding 2px 8px" in body
    assert "3px 9px" not in body
    # Section indent and switch inset: 16px -> 14px.
    assert "padding-left 14px" in body
    assert "右端から14px" in body
    assert "padding-left 16px" not in body
    assert "右端から16px" not in body


def test_catalog_and_screen_spec_follow():
    catalog = (REPO_ROOT / "web" / "app" / "templates"
               / "component_catalog.html").read_text(encoding="utf-8")
    assert "右端から14px" in catalog
    assert "左余白 14px" in catalog
    screen = (REPO_ROOT / "docs" / "screens"
              / "component-catalog.md").read_text(encoding="utf-8")
    # The screen spec does not restate the DESIGN.md value; it
    # references the component catalog entry instead (Issue #726).
    assert "部品目録の「スイッチ」に合わせて" in screen
    assert "右端14px" not in screen
    assert "右端16px" not in screen
