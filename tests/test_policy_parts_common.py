"""Policy checkboxes (POLICY_PARTS): one shared implementation.

Issue #81: the policy parts list (値上がり / 配当 / 優待) and the
checkbox generation code for the policy editor were spelled out
twice -- once in candidates.html and once in master.html. This
change moves both into the shared script in base.html, with no
behaviour change:

- POLICY_PARTS is defined exactly once, in base.html, in the
  canonical order 値上がり -> 配当 -> 優待. Neither candidates.html
  nor master.html keeps its own definition.
- The checkbox generation (splitting the current policy on '・',
  building one checked-or-not checkbox per part) lives only in
  base.html. The two editor pages keep only their editor dialogs
  (openCandidateEditor / openBenefitEditor) and use the shared
  parts through it.
- Saving still joins the checked parts in POLICY_PARTS order with
  '・' (POLICY_PARTS.filter(...).join('・')), and that join logic
  also lives only in base.html.

What static tests cannot pin (left for the implementation /
review stage, following test_common_sort_memo.py's approach of
pinning shared fragments rather than names):

- The name and signature of the shared helper in base.html are the
  implementer's choice, so no test here calls it by name. That the
  two pages actually use the shared code is pinned indirectly:
  the fragments exist nowhere in the page templates, yet each
  rendered editor page still carries exactly one copy of them
  (the copy served from base.html), and a page with no policy
  editor of its own (/summary) receives them too.
- The JS join *order* cannot be executed without a browser. It is
  pinned statically (the join is a filter over POLICY_PARTS, which
  preserves the canonical order) plus by the server-side
  roundtrips that already exist: test_candidates.py and
  test_master_page.py store and read back '配当・優待' verbatim
  through the API. Visual / operational equivalence of the
  dialogs is for the screenshot check in the PR pipeline.

Red / Green against the pre-change code:

- Red: POLICY_PARTS defined in base.html only (today: defined in
  candidates.html and master.html, not in base.html); generation
  and join fragments in base.html only (today: in the two pages,
  twice each); the shared script arriving on /summary.
- Green (regression pins, already true today and kept so): the
  canonical parts and their order wherever the definition lives,
  and each rendered editor page carrying exactly one copy of the
  definition / generation / join code.
"""
import re
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent
TEMPLATES_DIR = REPO_ROOT / "web" / "app" / "templates"

POLICY_PARTS = ["値上がり", "配当", "優待"]
PAGE_TEMPLATES = ["candidates.html", "dashboard.html"]

# The assignment that defines the parts list, in either spelling.
DEF_RE = re.compile(r"POLICY_PARTS\s*=\s*\[([^\]]*)\]")

# Fragments of the duplicated checkbox generation: parsing the
# current policy, and building one checkbox per part.
GENERATION_FRAGMENTS = [
    "POLICY_PARTS.map(",
    # ".split('・')" is not generation-specific any more: since
    # Issue #109 the dashboard filter also splits a row's saved
    # policy on '・' to match per part (test_policy_filter.py),
    # so it is no longer pinned to base.html alone.
    "currentParts.includes",
    "cb.type = 'checkbox'",
    "cb.checked = currentParts.includes",
]

# Saving: checked parts filtered in POLICY_PARTS order, joined.
JOIN_RE = re.compile(
    r"POLICY_PARTS\.filter\(.*?\)\s*\.join\('・'\)", re.DOTALL
)


def _sources():
    return {
        p.name: p.read_text(encoding="utf-8")
        for p in sorted(TEMPLATES_DIR.glob("*.html"))
    }


def _defined_parts(source):
    m = DEF_RE.search(source)
    if not m:
        return None
    return re.findall(r"'([^']*)'", m.group(1))


# ------------------------------------------------- definition: one, in base


def test_policy_parts_defined_only_in_base():
    sources = _sources()
    defining = [
        name for name, src in sources.items() if DEF_RE.search(src)
    ]
    assert defining == ["base.html"], (
        "POLICY_PARTS must be defined exactly once, in the shared "
        f"base.html; currently defined in {defining!r}"
    )


def test_policy_parts_canonical_order_in_base():
    base = _sources()["base.html"]
    assert _defined_parts(base) == POLICY_PARTS, (
        "the shared definition must list the parts in the "
        "canonical order 値上がり -> 配当 -> 優待 (saving joins "
        "in this order)"
    )


@pytest.mark.parametrize("template_name", PAGE_TEMPLATES)
def test_policy_parts_not_defined_in_page(template_name):
    src = _sources()[template_name]
    assert not DEF_RE.search(src), (
        f"{template_name} must not define POLICY_PARTS itself; "
        "it uses the shared definition from base.html"
    )


# ------------------------------------------- generation: one, in base


@pytest.mark.parametrize("fragment", GENERATION_FRAGMENTS)
def test_policy_generation_fragment_only_in_base(fragment):
    sources = _sources()
    holders = [
        name for name, src in sources.items() if fragment in src
    ]
    assert holders == ["base.html"], (
        f"policy checkbox generation fragment {fragment!r} must "
        f"live only in base.html; currently in {holders!r}"
    )


@pytest.mark.parametrize("template_name", PAGE_TEMPLATES)
def test_page_keeps_its_editor_dialog(template_name):
    # Regression pin: commonising the policy parts must not remove
    # either page's editor dialog entry point.
    src = _sources()[template_name]
    editor = (
        "openCandidateEditor"
        if template_name == "candidates.html"
        else "_benefit_editor.html"
    )
    assert editor in src


# ------------------------------------------------- saving join: one, in base


def test_policy_save_join_only_in_base_in_parts_order():
    sources = _sources()
    assert JOIN_RE.search(sources["base.html"]), (
        "base.html must save the policy as the checked parts, "
        "filtered over POLICY_PARTS (so the canonical order is "
        "kept) and joined with '・'"
    )
    for name in PAGE_TEMPLATES:
        assert ".join('・')" not in sources[name], (
            f"{name} must not join the policy parts itself; the "
            "shared code in base.html does it"
        )
        assert "POLICY_PARTS.filter" not in sources[name]


# ------------------------------------------- rendered pages (need the DB)


def test_shared_policy_script_arrives_on_page_without_editor(client, db):
    # /summary has no policy editor of its own. The definition and
    # the generation code still arriving proves they are served
    # from the shared base template, not copied into the pages
    # that edit policies (same proof as the shared sort wiring).
    from conftest import seed_settings

    seed_settings(db)
    page = client.get("/summary").text
    assert _defined_parts(page) == POLICY_PARTS
    assert page.count("POLICY_PARTS.map(") == 1
    assert JOIN_RE.search(page)


@pytest.mark.parametrize(
    "path", ["/candidates", "/"], ids=["candidates", "holdings"]
)
def test_editor_page_renders_shared_policy_code_exactly_once(
    client, db, path
):
    from conftest import seed_settings

    seed_settings(db)
    page = client.get(path).text
    # Exactly one copy of each piece reaches the browser: the
    # shared copy from base.html, with no per-page duplicate.
    assert page.count("POLICY_PARTS =") == 1, path
    assert _defined_parts(page) == POLICY_PARTS, path
    assert page.count("POLICY_PARTS.map(") == 1, path
    assert page.count(".join('・')") == 1, path
