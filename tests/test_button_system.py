"""Buttons follow one system: the design is chosen by attribute.

Owner decision (Issue #93): the design side offers a small set of
button types, and which type a button gets is decided by its
attributes -- its role and where it sits:

- page main action         -> navy background, white text
- page sub action          -> white background, navy text, border
- in a table row (normal)  -> small, white background, ink text,
                              border
- in a table row (danger:  -> small, white background, red text,
  delete / cancel)            border
- dialog confirm           -> the main-action type (danger
                              background when the action is
                              dangerous)
- dialog cancel            -> the sub-action type

DESIGN.md section 6 records this as an attribute table, and app.css
must define every button class the templates use. The bug that
motivated this spec: the history screen's cancel buttons carried
class "cancelbtn", which app.css never defined, so they rendered
with the browser default look while the neighbouring delete button
(class "delbtn") used the shared row/danger look.

Hooks fixed by this spec:

- Every class carried by a <button> in the templates -- plus the
  classes base.html's showDialog puts on the buttons it builds
  (dlg-cancel, dlg-danger) -- is defined in app.css. An undefined
  button class must not exist.
- .cancelbtn is the row/danger type: the same size (font-size,
  padding, radius) and the same colour system (surface background,
  border-input border, danger text) as .delbtn. Sharing one rule
  through a selector list (.delbtn, .cancelbtn) satisfies this.
- .rowbtn is the row/normal type: the same size and frame as
  .delbtn (font-size, padding, radius, surface background,
  border-input border) with ink text (var(--color-ink)). The
  row's edit / history buttons use it. No <button> overrides its
  colour through a style attribute -- the escape hatch the first
  implementation used (class delbtn plus style="color:...") must
  not come back.
- The DESIGN.md button entry states the attribute rule and carries
  the six-row correspondence table. It also records the grouping
  rule: means that serve the same purpose share one type.
"""
import re
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent
TEMPLATES_DIR = REPO_ROOT / "web" / "app" / "templates"
DESIGN_MD = REPO_ROOT / "DESIGN.md"

# Classes base.html's showDialog assigns to the <button> elements
# it builds (the cancel and confirm buttons). They belong to the
# button system even though no template writes them literally.
DIALOG_BUTTON_CLASSES = {"dlg-cancel", "dlg-danger"}


def _template_button_classes():
    classes = set()
    for path in sorted(TEMPLATES_DIR.glob("*.html")):
        text = path.read_text(encoding="utf-8")
        for tag in re.findall(r"<button\b[^>]*>", text):
            m = re.search(r'class="([^"]*)"', tag)
            if m:
                classes.update(m.group(1).split())
    return classes


BUTTON_CLASSES = sorted(
    _template_button_classes() | DIALOG_BUTTON_CLASSES
)


@pytest.fixture()
def rules(client):
    # Parse app.css into (selector, body) pairs, following
    # test_switch_ui.py: selectors are normalised (whitespace
    # collapsed, quotes dropped) so the assertions pin the hook,
    # not the exact spelling.
    css_text = client.get("/static/app.css").text
    pairs = []
    for selector, body in re.findall(r"([^{}]+)\{([^}]*)\}", css_text):
        sel = " ".join(selector.split()).replace('"', "")
        pairs.append((sel, body))
    return pairs


def _defined_classes(rules):
    defined = set()
    for sel, _body in rules:
        defined.update(re.findall(r"\.([a-zA-Z][\w-]*)", sel))
    return defined


def _class_rule(rules, class_name):
    # Body of the rule that styles .<class_name> on its own. The
    # class may share a rule through a selector list (for example
    # ".delbtn, .cancelbtn { ... }").
    target = "." + class_name
    for sel, body in rules:
        parts = [part.strip() for part in sel.split(",")]
        if target in parts:
            return body
    raise AssertionError(f"app.css has no rule for {target!r}")


def _declarations(body):
    decls = {}
    for chunk in body.split(";"):
        if ":" in chunk:
            name, value = chunk.split(":", 1)
            decls[name.strip()] = " ".join(value.split())
    return decls


# ------------------------------------------- no undefined button class


@pytest.mark.parametrize("class_name", BUTTON_CLASSES)
def test_button_class_is_defined_in_app_css(rules, class_name):
    assert class_name in _defined_classes(rules), (
        f"class {class_name!r} is carried by a <button>, but "
        "app.css defines no rule for it, so the button renders "
        "with the browser default look"
    )


# ---------------------------------- cancel button = row/danger type


def test_cancelbtn_matches_delbtn_size(rules):
    cancel = _declarations(_class_rule(rules, "cancelbtn"))
    delete = _declarations(_class_rule(rules, "delbtn"))
    for prop in ("font-size", "padding", "border-radius"):
        assert cancel.get(prop) == delete.get(prop), (
            f".cancelbtn must share the row-button size with "
            f".delbtn ({prop}: {cancel.get(prop)!r} != "
            f"{delete.get(prop)!r})"
        )


def test_cancelbtn_uses_row_danger_colours(rules):
    cancel = _declarations(_class_rule(rules, "cancelbtn"))
    delete = _declarations(_class_rule(rules, "delbtn"))
    for prop in ("background", "border", "color"):
        assert cancel.get(prop) == delete.get(prop), (
            f".cancelbtn must share the row/danger colours with "
            f".delbtn ({prop}: {cancel.get(prop)!r} != "
            f"{delete.get(prop)!r})"
        )
    assert "var(--color-danger)" in cancel.get("color", "")


# -------------------------------------- row (normal) type: .rowbtn

# Buttons that carry the row/normal type, identified by the data
# attribute each screen's script hooks on: the edit buttons of the
# candidates / master / benefit-memo tables. (The holdings table's
# history button was replaced by a link to the stock detail page
# in the Issue #75 navigation move, so it is no longer a button.)
ROW_NORMAL_BUTTONS = [
    ("candidates.html", "data-edit-candidate"),
    ("master.html", "data-edit-benefit"),
    ("benefit_memos.html", "data-edit-memo"),
]


def _button_tag(template_name, data_attr):
    text = (TEMPLATES_DIR / template_name).read_text(encoding="utf-8")
    if template_name == "dashboard.html":
        # #262 単位D: 保有株一覧の行は dashboard_rows.html に分離した。
        text += (TEMPLATES_DIR / "dashboard_rows.html").read_text(
            encoding="utf-8")
    if template_name == "master.html":
        # #262 単位E: マスタの行は master_rows.html に分離した。
        text += (TEMPLATES_DIR / "master_rows.html").read_text(
            encoding="utf-8")
    if template_name == "candidates.html":
        # #262 単位F: 購入候補の行は candidates_rows.html に分離した。
        text += (TEMPLATES_DIR / "candidates_rows.html").read_text(
            encoding="utf-8")
    if template_name == "benefit_memos.html":
        # #262 単位G: 優待メモの行は benefit_memos_rows.html に分離した。
        text += (TEMPLATES_DIR / "benefit_memos_rows.html").read_text(
            encoding="utf-8")
    for tag in re.findall(r"<button\b[^>]*>", text):
        if data_attr in tag:
            return tag
    raise AssertionError(
        f"{template_name} has no <button> carrying {data_attr}"
    )


def test_rowbtn_shares_delbtn_size_and_frame(rules):
    normal = _declarations(_class_rule(rules, "rowbtn"))
    delete = _declarations(_class_rule(rules, "delbtn"))
    for prop in ("font-size", "padding", "border-radius",
                 "background", "border"):
        assert normal.get(prop) == delete.get(prop), (
            f".rowbtn must share the row-button size and frame "
            f"with .delbtn ({prop}: {normal.get(prop)!r} != "
            f"{delete.get(prop)!r})"
        )


def test_rowbtn_uses_ink_text(rules):
    normal = _declarations(_class_rule(rules, "rowbtn"))
    assert "var(--color-ink)" in normal.get("color", ""), (
        ".rowbtn is the row/normal type: its text colour must be "
        "the ink token, not the danger colour of .delbtn"
    )


@pytest.mark.parametrize(
    "template_name,data_attr", ROW_NORMAL_BUTTONS,
    ids=[name for name, _attr in ROW_NORMAL_BUTTONS],
)
def test_row_normal_button_uses_rowbtn(template_name, data_attr):
    tag = _button_tag(template_name, data_attr)
    m = re.search(r'class="([^"]*)"', tag)
    classes = m.group(1).split() if m else []
    assert "rowbtn" in classes, (
        f"the {data_attr} button in {template_name} must use the "
        f"row/normal type (.rowbtn), not {classes!r}"
    )
    assert "delbtn" not in classes, (
        f"the {data_attr} button in {template_name} is not a "
        "danger action; it must not wear the row/danger class"
    )


def test_no_button_overrides_colour_via_style_attribute():
    offenders = []
    for path in sorted(TEMPLATES_DIR.glob("*.html")):
        text = path.read_text(encoding="utf-8")
        for tag in re.findall(r"<button\b[^>]*>", text):
            m = re.search(r'style="([^"]*)"', tag)
            if m and "color" in m.group(1):
                offenders.append(f"{path.name}: {tag}")
    assert not offenders, (
        "a button's colour must come from its type class, never "
        "from a style attribute override: " + "; ".join(offenders)
    )


# ------------------------------------------------------- DESIGN.md


def _design_button_entry():
    text = DESIGN_MD.read_text(encoding="utf-8")
    section = text.split("## 6.", 1)[1].split("## 7.", 1)[0]
    start = section.index("**ボタン**")
    end = section.index("**入力欄**")
    return section[start:end]


def _design_table_rows():
    entry = _design_button_entry()
    rows = [
        line.strip()
        for line in entry.splitlines()
        if line.strip().startswith("|")
    ]
    # Drop the header row and the separator row; what remains must
    # be one row per attribute mapping.
    return [
        row
        for row in rows
        if "---" not in row and "属性" not in row
    ]


def test_design_md_button_entry_states_attribute_rule_with_table():
    entry = _design_button_entry()
    # The rule itself is written down: the type follows the
    # button's attributes.
    assert "属性" in entry
    rows = [
        line.strip()
        for line in entry.splitlines()
        if line.strip().startswith("|")
    ]
    # A real Markdown table: header, separator, and at least the
    # six mapping rows.
    assert any("---" in row for row in rows), (
        "the button entry must carry the correspondence as a table"
    )
    assert len(_design_table_rows()) >= 6


# Each mapping: groups of alternative words; a table row covers the
# mapping when every group has one alternative present in the row.
MAPPINGS = [
    (("主アクション",), ("navy",)),
    (("副アクション",), ("navy",)),
    (("行内",), ("通常",), ("ink",)),
    (("行内",), ("危険",), ("赤", "danger")),
    (("ダイアログ",), ("確定",), ("主要", "danger")),
    (("ダイアログ",), ("取消",), ("副",)),
]


@pytest.mark.parametrize(
    "groups",
    MAPPINGS,
    ids=["main", "sub", "row-normal", "row-danger",
         "dialog-confirm", "dialog-cancel"],
)
def test_design_md_button_table_covers_mapping(groups):
    rows = _design_table_rows()
    for row in rows:
        if all(
            any(word in row for word in group) for group in groups
        ):
            return
    raise AssertionError(
        f"no row of the DESIGN.md button table covers {groups!r}"
    )


def test_design_md_button_entry_states_grouping_rule():
    entry = _design_button_entry()
    # The grouping rule is written down next to the table: when
    # one action has several means, they share one type instead of
    # each taking the type its role alone would suggest.
    assert "同じ目的" in entry and "同じ型" in entry, (
        "the button entry must record the grouping rule: means "
        "that serve the same purpose share one type"
    )
