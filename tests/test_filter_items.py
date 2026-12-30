"""Filter row design unit: one item per filter, not per label.

Issue #122. Agreed spec (this file is the executable form of it;
the implementation does not exist yet):

1. The holdings filter row (.filters in dashboard.html) changes
   its child unit from "a label wrapping one control" to "a
   filter item". .filters aligns its items at the top:
   align-items: flex-start in app.css.
2. The policy filter is composed as ONE item with two rows
   inside it. Each row carries its own caption: row 1 is
   「選び方」 plus the match radios (name="f-policy-match",
   values any/all, any checked by default, as today); row 2 is
   「方針」 plus the checkbox group (container
   id="f-policy-checks", as today). The word 「一致」 no longer
   appears in the filter row. The labels of the radios and
   checkboxes INSIDE the group must not receive the .filters
   label box style (white surface, border, thick left bar).
3. Filtering behaviour does not change: the part-wise any/all
   matching, the empty-policy handling and "no box checked =
   no policy filtering" stay as tests/test_policy_filter.py
   defines them (that file is untouched by this change).
4. The other items (search / count badge / account / pnl /
   yield type / lower / upper bound) keep their controls and
   appearance.
5. DESIGN.md gains the filter type in the component catalog
   (item unit, composite items grouped as one item, plain
   controls inside, top alignment, wrapping per item), plus a
   short general principle, readable in the principles section:
   styling units follow meaning units (items); a composite
   item is composed as one item and its inner parts do not get
   the item style.

What is deliberately NOT pinned (implementer's freedom): the
class names and element types used to build an item or a group,
and the mechanism that keeps the box style off the inner labels
(scoping the box rule to item labels, resetting it for inner
labels, or not using <label> for the inner captions at all are
all acceptable). Only the observable structure above is pinned,
following the static fragment/structure style of
test_policy_filter.py / test_policy_parts_common.py.

Note for the implementation stage: two rendered assertions in
test_policy_filter.py still refer to the old 「一致」 caption
(test_dashboard_renders_match_radios_any_default and
test_dashboard_match_row_comes_before_checks_row). Spec item 2
removes that word, so those assertions belong to the old design
and will need updating there; the behaviour pins in that file
(part matching, any/all, empty policy, no-check = no filtering)
are unaffected.

Red / Green against the pre-change code:

- Red: .filters align-items is center, not flex-start; the
  filter row still says 「方針　一致」 and has no 「選び方」 row
  caption with 「方針」 on the second row; the bare
  ".filters label" box rule reaches the inner radio/checkbox
  labels with no scoping, reset or label-free alternative;
  DESIGN.md has neither the filter item type in the catalog
  nor the styling-unit principle in section 1.
- Green (regression pins, already true today and kept so): the
  policy group already sits in one direct child of .filters
  containing only the policy controls; the match radios keep
  name/values/default; the other filter controls render.
"""
import re
from html.parser import HTMLParser
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
DASHBOARD_TEMPLATE = (
    REPO_ROOT / "web" / "app" / "templates" / "dashboard.html"
)
BASE_TEMPLATE = REPO_ROOT / "web" / "app" / "templates" / "base.html"
APP_CSS = REPO_ROOT / "web" / "app" / "static" / "app.css"
DESIGN_MD = REPO_ROOT / "DESIGN.md"

OTHER_FILTER_IDS = (
    "f-count", "f-q", "f-account", "f-pnl",
    "f-ybuy-max", "f-ybuy-min", "f-ynow-max", "f-ynow-min",
    "f-ybnow-max", "f-ybnow-min",
)


def _src():
    return DASHBOARD_TEMPLATE.read_text(encoding="utf-8")


def _css():
    return APP_CSS.read_text(encoding="utf-8")


def _filters_block(source):
    """The .filters element's markup (template source)."""
    start = source.index('class="filters"')
    end = source.index('id="f-count"')
    return source[start:end]


def _rendered_filters(page):
    return page[page.index('class="filters"'):page.index('id="holdings"')]


# ------------------------------------------------------- tiny DOM

_VOID = {
    "input", "br", "hr", "img", "meta", "link", "area", "base",
    "col", "embed", "source", "track", "wbr",
}


class _Node:
    def __init__(self, tag, attrs, parent=None):
        self.tag = tag
        self.attrs = dict(attrs)
        self.parent = parent
        self.children = []
        self.texts = []

    def walk(self):
        yield self
        for child in self.children:
            yield from child.walk()

    def text(self):
        parts = list(self.texts)
        for child in self.children:
            parts.append(child.text())
        return "".join(parts)


class _Tree(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.root = _Node("[root]", [])
        self.stack = [self.root]

    def handle_starttag(self, tag, attrs):
        node = _Node(tag, attrs, self.stack[-1])
        self.stack[-1].children.append(node)
        if tag not in _VOID:
            self.stack.append(node)

    def handle_startendtag(self, tag, attrs):
        node = _Node(tag, attrs, self.stack[-1])
        self.stack[-1].children.append(node)

    def handle_endtag(self, tag):
        for i in range(len(self.stack) - 1, 0, -1):
            if self.stack[i].tag == tag:
                del self.stack[i:]
                return

    def handle_data(self, data):
        self.stack[-1].texts.append(data)


def _dom(source):
    parser = _Tree()
    parser.feed(source)
    return parser.root


def _find(root, pred):
    return [n for n in root.walk() if pred(n)]


def _policy_group(root):
    """Lowest common ancestor element of the match radios and
    the checks container: the element that groups them."""
    radios = _find(
        root, lambda n: n.attrs.get("name") == "f-policy-match"
    )
    checks = _find(
        root, lambda n: n.attrs.get("id") == "f-policy-checks"
    )
    assert radios, "match radios (name=\"f-policy-match\") not found"
    assert checks, "checks container (id=\"f-policy-checks\") not found"

    def ancestors(node):
        out = []
        while node is not None:
            out.append(node)
            node = node.parent
        return out

    radio_anc = ancestors(radios[0])
    for anc in ancestors(checks[0]):
        if anc in radio_anc:
            return anc
    raise AssertionError("radios and checks share no ancestor")


# ------------------------------------------------------- CSS rules

def _css_rules():
    """(selector, body) pairs, selectors split on commas."""
    rules = []
    for selector, body in re.findall(r"([^{}]+)\{([^{}]*)\}", _css()):
        for one in selector.split(","):
            rules.append((one.strip(), body))
    return rules


def _is_reset(body, prop):
    return re.search(
        rf"{prop}\s*:\s*(none|0\b|transparent|unset|inherit|initial)",
        body,
    )


# ---------------------------------------------------------- layout

def test_filters_align_items_is_flex_start():
    m = re.search(r"\.filters\s*\{([^}]*)\}", _css())
    assert m, "app.css must define the .filters container rule"
    assert re.search(r"align-items\s*:\s*flex-start", m.group(1)), (
        ".filters must align its items at the top "
        "(align-items: flex-start) now that the child unit is a "
        "filter item whose height varies (e.g. the two-row "
        f"policy item); current rule: {m.group(1).strip()!r}"
    )


def test_policy_group_is_one_direct_item_of_filters():
    root = _dom(_src())
    filters = _find(
        root,
        lambda n: "filters" in (n.attrs.get("class") or "").split(),
    )
    assert filters, ".filters element not found in dashboard.html"
    group = _policy_group(root)
    assert group.parent is filters[0], (
        "the policy radios and the policy checks must be grouped "
        "inside a single element that is a direct child (one "
        "item) of .filters, not spread over several children"
    )
    inside_ids = {
        n.attrs.get("id") for n in group.walk() if n.attrs.get("id")
    }
    leaked = inside_ids & (set(OTHER_FILTER_IDS) - {"f-count"})
    assert not leaked, (
        "the policy item must contain only the policy controls; "
        f"it also wraps other filters: {sorted(leaked)!r}"
    )
    assert "f-policy-checks" in inside_ids


# ------------------------------------------------- policy item rows

def test_policy_rows_carry_choice_and_policy_captions():
    block = _filters_block(_src())
    assert "選び方" in block, (
        "row 1 of the policy item needs its own caption 「選び方」 "
        "next to the match radios"
    )
    positions = (
        block.index("選び方"),
        block.index('name="f-policy-match"'),
        block.index("方針"),
        block.index('id="f-policy-checks"'),
    )
    assert positions == tuple(sorted(positions)), (
        "the policy item is two rows: 「選び方」 + radios on row 1, "
        "then 「方針」 + the checks container on row 2 (in that "
        f"order); got positions {positions!r}"
    )
    group = _policy_group(_dom(_src()))
    group_text = group.text()
    assert "選び方" in group_text and "方針" in group_text, (
        "both row captions must live inside the single policy item"
    )


def test_filter_row_has_no_match_wording_in_template():
    block = _filters_block(_src())
    assert "一致" not in block, (
        "the word 「一致」 must leave the filter row: the match "
        "radios are captioned 「選び方」 and the checkboxes 「方針」"
    )


def test_rendered_filter_row_has_no_match_wording(client, db):
    from conftest import seed_settings

    seed_settings(db)
    filters = _rendered_filters(client.get("/").text)
    assert "一致" not in filters, (
        "the rendered filter row must not show 「一致」 any more"
    )
    assert "選び方" in filters and "方針" in filters


def test_rendered_policy_rows_order_and_radios(client, db):
    from conftest import seed_settings

    seed_settings(db)
    page = client.get("/").text
    filters = _rendered_filters(page)
    positions = (
        filters.index("選び方"),
        filters.index('name="f-policy-match"'),
        filters.index("方針"),
        filters.index('id="f-policy-checks"'),
    )
    assert positions == tuple(sorted(positions)), (
        "rendered policy item: 「選び方」 + radios first, "
        "「方針」 + checks second"
    )
    radios = [
        r for r in re.findall(r'<input[^>]*type="radio"[^>]*>', page)
        if 'name="f-policy-match"' in r
    ]
    assert len(radios) == 2
    values = sorted(
        re.search(r'value="([^"]*)"', r).group(1) for r in radios
    )
    assert values == ["all", "any"]
    checked = [r for r in radios if "checked" in r]
    assert len(checked) == 1 and 'value="any"' in checked[0], (
        "any (いずれか) stays the default match mode"
    )
    assert "いずれか" in filters and "すべて" in filters, (
        "the radio captions いずれか / すべて stay as they are"
    )


# ------------------------------------------- inner labels: no box

def _inner_captions_use_no_label_element():
    """True when neither the radios in dashboard.html nor the
    JS-built checkboxes use a <label> element at all."""
    block = _filters_block(_src())
    template_uses_label = bool(
        re.search(r"<label[^>]*>\s*<input[^>]*name=\"f-policy-match\"", block)
        or re.search(
            r"<input[^>]*name=\"f-policy-match\"[^>]*>\s*[^<]*</label>",
            block,
        )
    )
    base = BASE_TEMPLATE.read_text(encoding="utf-8")
    js_builds_label = (
        "createElement('label')" in base
        or 'createElement("label")' in base
    )
    return not template_uses_label and not js_builds_label


def test_inner_labels_have_no_box_style():
    if _inner_captions_use_no_label_element():
        return  # no inner <label> exists for the box rule to hit
    rules = _css_rules()
    box_rules = [
        sel for sel, body in rules
        if ".filters" in sel and "label" in sel
        and ("background" in body or "border" in body)
    ]
    bare = [sel for sel in box_rules if sel == ".filters label"]
    if not bare:
        return  # box style is scoped to item labels (or absent)
    resets = [
        sel for sel, body in rules
        if sel.startswith(".filters") and "label" in sel
        and sel != ".filters label"
        and _is_reset(body, "background") and _is_reset(body, "border")
    ]
    assert resets, (
        "the bare \".filters label\" box style (white surface, "
        "border, thick left bar) reaches every label inside "
        ".filters, including the match-radio and policy-checkbox "
        "labels inside the policy item. Scope the box style to "
        "the item labels, add a reset for the inner labels, or "
        "stop using <label> for the inner captions -- any of "
        "these keeps the inner controls plain, as DESIGN.md's "
        "filter type requires"
    )


# ------------------------------------------------ regression pins

def test_other_filter_items_preserved_in_template():
    block = _filters_block(_src())
    # #262 単位D: 件数表示（f-count）は DESIGN.md の表の仕様どおり
    # フィルタ行には置かず、表のツールバー行の左端へ移した。
    for element_id in tuple(
            i for i in OTHER_FILTER_IDS if i != "f-count"):
        assert f'id="{element_id}"' in block, (
            f"the {element_id} filter item must stay in the "
            "filter row (appearance of the other items is kept)"
        )
    assert 'id="f-count"' in _src(), (
        "the f-count display must stay on the page (in the "
        "table toolbar row, per the table class in DESIGN.md)"
    )


def test_other_filter_items_preserved_rendered(client, db):
    from conftest import seed_settings

    seed_settings(db)
    filters = _rendered_filters(client.get("/").text)
    for element_id in OTHER_FILTER_IDS:
        assert f'id="{element_id}"' in filters, element_id
    for caption in ("検索", "口座", "損益額", "利回り", "下限", "上限"):
        assert caption in filters, caption


# --------------------------------------------------------- DESIGN.md

def _design_filter_entry():
    design = DESIGN_MD.read_text(encoding="utf-8")
    start = design.index("**フィルタ**")
    end = design.index("\n- **", start)
    return design[start:end]


def _design_principles():
    design = DESIGN_MD.read_text(encoding="utf-8")
    return design[design.index("## 1. 原則"):design.index("## 2. カラー")]


def test_design_catalog_describes_filter_item_type():
    entry = _design_filter_entry()
    missing = []
    if "項目" not in entry:
        missing.append("項目を単位とする型")
    if "複合" not in entry:
        missing.append("複合項目のグループ化")
    if "内側" not in entry:
        missing.append("内側の扱い")
    if "素のコントロール" not in entry and "素の" not in entry:
        missing.append("内側は素のコントロール")
    if "上揃え" not in entry and "flex-start" not in entry:
        missing.append("上揃え")
    if "折り返" not in entry:
        missing.append("項目単位の折り返し")
    assert not missing, (
        "DESIGN.md's catalog entry for フィルタ must describe "
        "the item-based filter type; missing: " + "、".join(missing)
    )


def test_design_principle_style_unit_follows_meaning_unit():
    principles = _design_principles()
    missing = []
    if "スタイル" not in principles:
        missing.append("スタイルを付ける単位への言及")
    if "意味の単位" not in principles:
        missing.append("意味の単位（項目）")
    if "複合項目" not in principles:
        missing.append("複合項目は1つの項目として組む")
    if "内側" not in principles:
        missing.append("内側の部品に項目のスタイルを付けない")
    assert not missing, (
        "DESIGN.md section 1 (原則) must state, briefly and as a "
        "principle, that the styling unit follows the meaning "
        "unit (the item), composite items are composed as one "
        "item, and inner parts do not get the item style; "
        "missing: " + "、".join(missing)
    )
