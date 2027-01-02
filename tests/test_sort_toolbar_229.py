"""Issue #229: the sort clear button overlaps the count pill above
the candidates table.

Spec (agreed for Issue #229):

- On the candidates screen the shared "ソートをクリア" button
  (#217, built by base.html's common script and inserted directly
  before the table's .tblwrap) is drawn on top of the
  "登録件数：N件" pill (.fcount) that sits just above the table.
- The fix treats the strip directly above each table as one
  toolbar row on a single line: the count display sits on the
  left, the operation buttons grouped at the right end
  (for the stock list, in the order clear / CSV export /
  column toggle since #1028), vertically centred, with enough
  spacing that the elements never overlap. The same must hold
  on every other screen with a sortable table: the clear button
  must not overlap whatever already sits above the table
  (headings, count displays, filters, add buttons).

Contract -- the names and wiring these tests pin (the handover to
the implementation role; in the style of test_sort_persist_217.py
and test_common_sort_memo.py, which pin the shared sort wiring by
its literal form, and of test_button_system.py, which requires
every class used to be defined in app.css):

- Toolbar element: a ``div`` built by the shared script in
  base.html, exactly once per sortable table, carrying the class
  ``tbltoolbar`` -- spelled in the script as
  ``toolbar.className = 'tbltoolbar'`` after
  ``document.createElement('div')``. No page template spells
  ``tbltoolbar`` itself; the toolbar arrives from base.html only
  (it is present even on /summary, which has no sortable table).
- Placement: the toolbar is inserted immediately before the
  table's wrapper --
  ``anchor.parentNode.insertBefore(toolbar, anchor)`` where
  ``anchor`` is the table's ``.tblwrap`` (the variable the #217
  wiring already uses). The clear button is NOT inserted before
  the wrapper any more: ``insertBefore(clearBtn, anchor)`` must
  not appear.
- Clear button: the button the script already builds (label
  exactly "ソートをクリア", class ``subbtn``) is put inside the
  toolbar (``toolbar.insertBefore(clearBtn, ...)`` or
  ``toolbar.appendChild(clearBtn)``; the exact insertion point
  is the rendered order pinned by the e2e tests, not this
  layer). Its spacing is
  owned by the toolbar's CSS, so the script no longer sets an
  inline margin on it (``clearBtn.style.margin`` must not
  appear). The #217 behaviour itself is unchanged: the button
  still clears through ``localStorage.removeItem(
  sortStorageKey(table))`` and dispatches server-sort-clear so
  the page returns to the server-rendered default order.
- Count adoption: when the element immediately before the
  wrapper holds a ``.fcount`` (on /candidates the wrapper div
  holding the "登録件数：N件" pill), the shared script adopts
  that pill into the toolbar, as its left-hand element:
  it reads ``anchor.previousElementSibling``, finds the pill
  with ``querySelector('.fcount')`` into a variable named
  ``fcount``, and moves it with ``toolbar.appendChild(fcount)``
  BEFORE ``toolbar.appendChild(clearBtn)`` (left before right).
  A ``.fcount`` that is not in the immediately preceding element
  (the dashboard's pill lives inside .filters, with other
  elements in between) is not moved.
- Toolbar look (app.css, DESIGN.md's single source for style):
  a rule for ``.tbltoolbar`` defines a single flex row --
  ``display: flex`` and ``align-items: center`` (vertical
  centring) -- with a ``gap`` between its elements and a
  ``margin-bottom`` separating it from the table below.
  A toolbar button rule carries ``margin-left: auto``, which
  pushes the operation buttons to the right end of the row
  whether or not a count pill is present (the selector may be
  narrowed, e.g. to the first button, as long as the group is
  pushed right without gaps between the buttons).
  ``tbltoolbar`` must be a defined class in app.css (no
  undefined class, per test_button_system.py's rule).

留保 (per the pr-pipeline skill): the CI suite cannot execute
the browser JavaScript, so the actual rendered geometry -- the
boxes really not intersecting -- is pinned by the companion e2e
tests in tests_e2e/test_sort_toolbar_229.py. These tests are the
closest executable check on this layer: they pin the structure
and wiring of the shared script and of app.css. This does not
lower the 95% branch-coverage gate (no Python code changes).

Red / Green against the pre-change code:

- Red: every toolbar assertion below -- today the shared script
  builds no toolbar at all, inserts the clear button directly
  before .tblwrap with an inline margin, never adopts the
  preceding .fcount, and app.css defines no .tbltoolbar rule;
  on /candidates the rendered button box overlaps the pill.
- Green (regression pins, already true today and kept so):
  the candidates page carries exactly one .fcount pill, the
  clear button keeps its #217 label / class / clear wiring,
  and no page template holds its own copy of the toolbar.
"""
import re
from pathlib import Path

from conftest import seed_settings

TEMPLATES_DIR = (
    Path(__file__).resolve().parent.parent / "web" / "app" / "templates"
)

SORTABLE_PAGES = [
    "/",
    "/orders-and-stock-events",
    "/candidates",
    "/benefit-memos",
]
PLAIN_PAGE = "/summary"


def _near(text, anchor, needle, window=300):
    """True when needle occurs within window chars of anchor."""
    i = text.find(anchor)
    if i < 0:
        return False
    lo = max(0, i - window)
    return needle in text[lo : i + len(anchor) + window]


# ------------------------------------------------------------ CSS rules


def _css_rules(client):
    # Following test_button_system.py: parse app.css into
    # (selector, body) pairs, normalised, so the assertions pin
    # the hook, not the exact spelling.
    css_text = client.get("/static/app.css").text
    pairs = []
    for selector, body in re.findall(r"([^{}]+)\{([^}]*)\}", css_text):
        sel = " ".join(selector.split()).replace('"', "")
        pairs.append((sel, body))
    return pairs


def _class_rule(rules, selector):
    for sel, body in rules:
        parts = [part.strip() for part in sel.split(",")]
        if selector in parts:
            return body
    raise AssertionError(f"app.css has no rule for {selector!r}")


def _declarations(body):
    decls = {}
    for chunk in body.split(";"):
        if ":" in chunk:
            name, value = chunk.split(":", 1)
            decls[name.strip()] = " ".join(value.split())
    return decls


def _defined_classes(rules):
    defined = set()
    for sel, _body in rules:
        defined.update(re.findall(r"\.([a-zA-Z][\w-]*)", sel))
    return defined


# ------------------------------------------------------- toolbar wiring


def test_toolbar_is_built_by_the_shared_script(client, db):
    seed_settings(db)
    for path in SORTABLE_PAGES:
        page = client.get(path).text
        # One div per sortable table, built by the shared script
        # and given the toolbar class exactly once in the script.
        assert page.count("toolbar.className = 'tbltoolbar'") == 1, path
        assert _near(
            page, "toolbar.className = 'tbltoolbar'", "createElement('div')"
        ), path


def test_toolbar_wiring_arrives_from_the_shared_base(client, db):
    # /summary has tables but no sortable headers. The toolbar
    # wiring still arriving proves it is served from base.html,
    # not copied into the pages that sort.
    seed_settings(db)
    page = client.get(PLAIN_PAGE).text
    assert "toolbar.className = 'tbltoolbar'" in page
    assert "anchor.parentNode.insertBefore(toolbar, anchor)" in page


def test_toolbar_sits_immediately_before_the_table_wrapper(client, db):
    seed_settings(db)
    for path in SORTABLE_PAGES:
        page = client.get(path).text
        # The toolbar row is inserted where the clear button used
        # to be inserted: immediately before the .tblwrap anchor.
        assert "anchor.parentNode.insertBefore(toolbar, anchor)" in page, path
        # The clear button itself is no longer inserted there.
        assert "insertBefore(clearBtn, anchor)" not in page, path


def test_clear_button_lives_inside_the_toolbar(client, db):
    seed_settings(db)
    for path in SORTABLE_PAGES:
        page = client.get(path).text
        # #721/#1028: inserted into the (reused) toolbar row.
        # The rendered button order is pinned by the e2e tests;
        # here only that the button lands inside the toolbar.
        assert ("toolbar.insertBefore(clearBtn" in page
                or "toolbar.appendChild(clearBtn)" in page), path
        # Spacing belongs to the toolbar CSS, not to an inline
        # margin on the button (the pre-#229 wiring set one).
        assert "clearBtn.style.margin" not in page, path


def test_toolbar_adopts_the_preceding_fcount_as_its_left_element(
    client, db
):
    seed_settings(db)
    page = client.get("/candidates").text
    # The script looks only at the element immediately before the
    # wrapper and adopts a .fcount pill found inside it.
    assert "anchor.previousElementSibling" in page
    assert _near(
        page, "anchor.previousElementSibling", "querySelector('.fcount')",
        window=600,
    )
    # #721: the server-rendered toolbar row is reused as-is (the
    # count stays at its left end; moving it into a fresh row
    # shifted the table after display).
    assert "prev.classList.contains('tbltoolbar')" in page
    assert "toolbar = prev" in page
    assert ("toolbar.insertBefore(clearBtn" in page
            or "toolbar.appendChild(clearBtn)" in page)


# ---------------------------------------------------------- toolbar CSS


def test_tbltoolbar_class_is_defined_in_app_css(client):
    rules = _css_rules(client)
    assert "tbltoolbar" in _defined_classes(rules), (
        "the shared script builds elements with class 'tbltoolbar', "
        "but app.css defines no rule for it (undefined class)"
    )


def test_tbltoolbar_is_a_single_vertically_centred_row(client):
    decls = _declarations(_class_rule(_css_rules(client), ".tbltoolbar"))
    assert decls.get("display") == "flex", decls
    assert decls.get("align-items") == "center", decls
    # Spacing so elements in / below the row cannot touch: a gap
    # between the row's elements and a margin below the row.
    assert "gap" in decls, decls
    assert "margin-bottom" in decls, decls


def test_tbltoolbar_pushes_buttons_to_the_right_end(client):
    # #1028: the operation buttons are grouped at the right end.
    # Some toolbar button rule must carry margin-left: auto (the
    # selector may be narrowed to the first button of the group);
    # the rendered grouping itself is pinned by the e2e tests.
    rules = _css_rules(client)
    pushing = [
        sel for sel, body in rules
        if ".tbltoolbar" in sel and "button" in sel
        and _declarations(body).get("margin-left") == "auto"
    ]
    assert pushing, "no .tbltoolbar button rule pushes right with auto"


# --------------------------------------------------- regression pins


def test_candidates_page_keeps_exactly_one_fcount_pill(client, db):
    # Already true today: the pill the toolbar adopts is the one
    # static pill above the candidates table.
    seed_settings(db)
    page = client.get("/candidates").text
    assert page.count('class="fcount"') == 1
    assert "データ数：" in page


def test_clear_button_keeps_its_217_contract(client, db):
    # Already pinned by test_sort_persist_217.py; restated here so
    # this file fails if the toolbar move breaks the #217 wiring.
    seed_settings(db)
    page = client.get("/candidates").text
    assert page.count("ソートをクリア") == 1
    assert "clearBtn.className = 'subbtn'" in page
    assert "clearSavedSort(table)" in page


def test_no_page_template_keeps_its_own_toolbar():
    # Regression pin (already true today): the toolbar lives in
    # the shared base template only.
    # candidates.html (PR #330 review, docs/screens/stock-list.md):
    # spec requires a static .tbltoolbar row with the count at
    # its left end directly above the table; the shared script
    # adopts that sole .fcount child into the toolbar it builds
    # (sort-clear button at the right end) and removes the
    # emptied static row, so the rendered page has one toolbar.
    # dashboard.html / master.html / benefit_memos.html /
    # orders.html: same static form for the count display at the
    # left end of the toolbar row (tests/test_toolbar_count_
    # placement.py pins each count id in this form).
    # _investment_trusts_section.html: same static form for the
    # investment-trust table on the dashboard (Issue #90).
    for p in sorted(TEMPLATES_DIR.glob("*.html")):
        if p.name in (
            "base.html",
            "candidates.html",
            "dashboard.html",
            "benefit_memos.html",
            "orders.html",
            "_investment_trusts_section.html",
            # ai_screening.html: 同じ静的形式（件数は左端、#667）
            "ai_screening.html",
            # component_catalog.html: 部品見本の表も同じ静的形式
            # （件数は左端、列表示の見本は空のツールバー行を先に
            # 置いて表示後のずれを無くす、#721）
            "component_catalog.html",
        ):
            continue
        src = p.read_text(encoding="utf-8")
        assert "tbltoolbar" not in src, p.name


def test_candidates_count_at_left_end_of_static_tbltoolbar():
    src = (TEMPLATES_DIR / 'candidates.html').read_text(encoding='utf-8')
    m = re.search(r'<div class="tbltoolbar"><span class="fcount" id="cand-count">', src)
    assert m, 'candidates static tbltoolbar with cand-count at left end missing'
    tblwrap_at = src.index('<div class="tblwrap">')
    assert m.start() < tblwrap_at
    # 静的には件数の次が CSVエクスポートボタン。描画後の並び
    # （ソートをクリア → CSV → 列の表示、右端にまとめる）は
    # #1028 の E2E で固定する。
    assert src[m.end():tblwrap_at].strip().endswith('>CSVエクスポート</button></div>')
    assert src.count('id="cand-count"') == 1
