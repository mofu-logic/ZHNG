"""Issue #217: the chosen sort survives reloads, per table, with a
shared clear button.

Spec (agreed on Issue #217 and its decision comment):

- On every screen, the tables that use the shared column sorting
  (base.html's common script, th.sortable / data-v) keep the sort
  the user chose -- column and direction -- after the page is
  redrawn. In this app a redraw after an edit / add / delete is a
  location.reload(), so keeping the sort across a reload is the
  same mechanism as keeping it across the redraw.
- The state is kept even after the screen is closed and reopened:
  it is persisted on the client (localStorage), independently for
  each table.
- Every sortable table gets a shared "ソートをクリア" button that
  clears the sort (the page then returns to the server-rendered
  default order via the server-sort-clear event); clearing also
  deletes the saved state.
- The fix lives in the shared parts (base.html) only, so every
  screen behaves the same; no page template grows its own copy.

How the shared script is expected to be wired (the names below are
the contract these tests pin, in the style of
test_common_sort_memo.py, which pins the shared sort wiring by its
literal form):

- One key helper, sortStorageKey(table), derives the storage key
  from the table's own id -- 'sort:' + table.id -- so each table's
  state is independent, and the 'sort:' prefix is spelled exactly
  once in base.html (one source of truth for the key).
- Saving, restoring and clearing all go through that helper:
  localStorage.setItem(sortStorageKey(table), ...) on a header
  click, localStorage.getItem(sortStorageKey(table)) when the
  wiring runs, and localStorage.removeItem(sortStorageKey(table))
  from the clear button.
- Sorting itself happens on the server (#262, #288 PR-3): the
  shared script keeps only the saved state and the header
  indicator, and the restore-on-load path re-applies the saved
  state by marking the header and dispatching the
  server-sort-restore event for the page to re-fetch its rows.
- The saved value encodes both the column and the direction: the
  setItem call serialises them with JSON.stringify, and the
  restore path reads them back with JSON.parse.
- The clear button drops the saved state, clears the header's
  direction marker, and dispatches server-sort-clear so the page
  returns to the server-rendered default order.
- The clear button is built by the shared script (a button element
  whose label is exactly "ソートをクリア"), once per sortable
  table -- the label literal therefore appears exactly once in a
  rendered page (in the shared script, not per table).

留保 (per the pr-pipeline skill): the CI suite cannot execute the
browser JavaScript, so the JS behaviour itself -- the actual
reordering of rows in a live browser, the state surviving a real
reload -- is not exercised here. These tests are the closest
executable check: they pin the structure and wiring of the shared
script (persistence, restore and clear mechanisms and their
per-table keying) on the rendered pages and on the base template
source. The live behaviour remains for the merge-time browser
check of the changed screens.

Red / Green against the pre-change code:

- Red: every persistence / restore / clear assertion below --
  today the shared script keeps no sort state at all (localStorage
  is used only for the sidebar), builds no clear button, and a
  reload always falls back to the server-rendered order.
- Green (regression pins, already true today and kept so): every
  sortable table carries an id (the premise that makes per-table
  keys possible), and no page template other than base.html holds
  any sort-persistence code of its own.
"""
import re
from pathlib import Path

from conftest import seed_settings
from test_history_sort import _tables

TEMPLATES_DIR = (
    Path(__file__).resolve().parent.parent / "web" / "app" / "templates"
)

# Pages that render at least one sortable table, and a page with
# tables but no sortable headers (the shared script must still
# arrive there, proving it comes from base.html).
SORTABLE_PAGES = [
    "/",
    "/orders-and-stock-events",
    "/candidates",
    "/benefit-memos",
    "/master",
]
PLAIN_PAGE = "/summary"


def _base_source():
    return (TEMPLATES_DIR / "base.html").read_text(encoding="utf-8")


def _near(text, anchor, needle, window=300):
    """True when needle occurs within window chars of anchor."""
    i = text.find(anchor)
    if i < 0:
        return False
    lo = max(0, i - window)
    return needle in text[lo : i + len(anchor) + window]


def test_sort_key_is_derived_per_table_in_one_place():
    src = _base_source()
    # One helper derives the key, from the table's own id, with a
    # sort-specific prefix.
    m = re.search(r"function sortStorageKey\(table\)\s*\{([^}]*)\}", src)
    assert m is not None
    body = m.group(1)
    assert "'sort:'" in body
    assert "table.id" in body
    # The prefix is spelled exactly once in the whole template:
    # save / restore / clear never hard-code their own copy.
    assert src.count("'sort:'") == 1
    assert src.count("function sortStorageKey(") == 1


def test_sort_state_is_saved_and_read_back_on_every_sortable_page(
    client, db
):
    seed_settings(db)
    for path in SORTABLE_PAGES:
        page = client.get(path).text
        # #721: clicking a header saves the chosen sort key and
        # direction in this table's own cookie, so the server
        # renders the next page already in that order.
        assert "writeSortCookie(table, th.dataset.sort, dir)" in page, path
        assert "function sortCookieName(table)" in page, path
        # When the wiring runs the cookie is read back; the legacy
        # localStorage state is migrated to the cookie once.
        assert "readSortCookie(table)" in page, path
        assert "localStorage.getItem(sortStorageKey(table)" in page, path


def test_saved_sort_is_restored_via_the_server_event(client, db):
    # Updated for #721: with a cookie the server already rendered
    # the rows in the saved order, so restore only marks the
    # header and notifies the page with initial=true (no re-fetch).
    # Only the legacy localStorage migration carries initial=false.
    seed_settings(db)
    for path in SORTABLE_PAGES:
        page = client.get(path).text
        assert "new CustomEvent('server-sort-restore'" in page, path
        assert "initial: initial" in page, path
        assert "restore(idx, saved.dir, true)" in page, path


def test_sort_persistence_arrives_from_the_shared_base(client, db):
    # /summary has tables but no sortable headers. The persistence
    # wiring still arriving proves it is served from base.html,
    # not copied into the pages that sort.
    seed_settings(db)
    page = client.get(PLAIN_PAGE).text
    assert "function sortStorageKey(" in page
    assert "readSortCookie(table)" in page
    assert "ソートをクリア" in page


def test_clear_button_is_built_by_the_shared_script(client, db):
    seed_settings(db)
    for path in SORTABLE_PAGES:
        page = client.get(path).text
        # The button is created by the shared script, labelled
        # exactly "ソートをクリア"; the label literal appears once
        # per page (the script builds one button per sortable
        # table at runtime instead of spelling it out per table).
        assert page.count("ソートをクリア") == 1, path
        assert _near(page, "ソートをクリア", "createElement('button')"), path
        # Clearing drops this table's own cookie (and any legacy
        # localStorage state) through the shared helper.
        assert "clearSavedSort(table)" in page, path


def test_clear_drops_the_saved_state_and_notifies_the_server(client, db):
    # Clearing drops the saved state (cookie + legacy
    # localStorage) and dispatches server-sort-clear so the page
    # returns to the default order.
    seed_settings(db)
    for path in SORTABLE_PAGES:
        page = client.get(path).text
        assert "clearSavedSort(table)" in page, path
        assert "new CustomEvent('server-sort-clear')" in page, path
        assert "initialRows" not in page, path


def test_every_sortable_table_has_an_id_for_its_own_key(client, db):
    # Regression pin (already true today): per-table persistence
    # keys are derived from the table id, so every table that
    # carries sortable headers must carry an id.
    seed_settings(db)
    for path in SORTABLE_PAGES:
        page = client.get(path).text
        for table in _tables(page):
            sortable = [
                h
                for h in table["headers"]
                if "sortable" in h["attrs"].get("class", "").split()
            ]
            if sortable:
                assert table["id"], (path, table["id"])


def test_no_page_template_keeps_its_own_sort_persistence():
    # Regression pin (already true today): the persistence and the
    # clear button live in the shared base template only. No other
    # template may spell the mechanism out for its own tables.
    for p in sorted(TEMPLATES_DIR.glob("*.html")):
        if p.name == "base.html":
            continue
        src = p.read_text(encoding="utf-8")
        assert "sortStorageKey" not in src, p.name
        assert "applySort" not in src, p.name
        assert "ソートをクリア" not in src, p.name
