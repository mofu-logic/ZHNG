"""Issue #288 (item 4 / PR-3): the client-side sort path in
base.html's shared script is removed; the server-side sort wiring
stays.

Spec (Issue #288, item 4; DESIGN.md section 6 makes server-side
(DB) sorting the canonical form):

- Every sortable table in the app is marked
  data-sort-mode="server" (pinned by the *_server_sort_262 tests),
  so the shared script's client-side path -- the routine that
  reorders DOM rows in the browser -- is unreachable dead code,
  confirmed by the type audit of 2026-12-06.
- base.html therefore loses:
  * applySort -- the client-side row-reordering routine (its
    definition and every call site: the header-click fallback and
    the saved-sort restore fallback);
  * restoreInitialRows -- putting the captured initial rows back
    when the sort is cleared on a non-server table;
  * the branches that only served those routines: the non-server
    branch of the header-click handler, the else branch of the
    saved-sort restore, and the non-server branch of the clear
    button. With them goes the machinery only they used: the
    per-table capture of the initial row order (initialRows) and
    the reads of th.dataset.type (the client comparator's column
    type; the server path keys off data-sort, not data-type).
- What stays (the server-side sort mechanism, unchanged):
  * the three events the pages listen for -- server-sort-change
    (header click), server-sort-clear (clear button) and
    server-sort-restore (saved state on load) -- dispatched from
    base.html as CustomEvents;
  * the per-table saved state: sortStorageKey(table) and the
    localStorage setItem / getItem / removeItem calls through it;
  * the header indicator: markSortHeader appends the ▲ / ▼ marker
    and clearSortHeaders removes it;
  * the shared "ソートをクリア" button, still built by the shared
    script;
  * stripeVisibleRows, which the static-table striping at the end
    of the shared script also relies on (it is not sort-only).

How these tests pin it (in the style of test_sort_persist_217.py
and test_dialog_shell_259.py, which pin the shared script by its
literal form on the template source): the assertions run on the
base.html source itself, so no database or browser is needed.

Note for the implementation role: two older pins contradict this
spec and must be revisited when the removal lands --
test_sort_persist_217.py's
test_saved_sort_is_reapplied_by_one_shared_routine (pins applySort)
and test_clear_restores_the_captured_initial_order (pins
initialRows), plus test_sort_toolbar_229.py's contract note that
the clear button "restores the captured initial order". The other
#217 / #229 pins (per-table key, save / restore / clear through
localStorage, the clear button and its toolbar) stay valid: the
server path keeps the saved state, and clearing still drops it.

留保 (per the pr-pipeline skill): the CI suite cannot execute the
browser JavaScript, so the live behaviour -- a header click really
reaching the server and the rows coming back re-sorted -- is not
exercised here. These tests pin the structure of the shared
script: the dead path is gone and the server path's wiring is
intact. The live behaviour remains for the merge-time browser
check, and the server round-trip itself is covered by the
*_server_sort_262 endpoint tests.

Red / Green against the pre-change code:

- Red: every removal assertion below -- today base.html defines
  applySort and restoreInitialRows, calls applySort from the
  click handler and the restore path, restores initialRows from
  the clear button, captures initialRows per table and reads
  th.dataset.type for the client comparator.
- Green (regression pins, already true today and kept so): the
  server-sort events, the saved-state helpers, the header
  markers, the clear button and stripeVisibleRows are all present
  in base.html, and no other template holds the client routines.
"""
from pathlib import Path

TEMPLATES_DIR = (
    Path(__file__).resolve().parent.parent / "web" / "app" / "templates"
)


def _base_source():
    return (TEMPLATES_DIR / "base.html").read_text(encoding="utf-8")


# ------------------------------------------------- client path gone


def test_apply_sort_routine_is_gone_from_base():
    src = _base_source()
    # Neither the definition nor any call site may remain: the
    # name itself is the client-side reordering routine.
    assert "applySort" not in src


def test_restore_initial_rows_routine_is_gone_from_base():
    src = _base_source()
    assert "restoreInitialRows" not in src


def test_initial_row_capture_is_gone_from_base():
    # The initial (server-rendered) row order was captured per
    # table only so the client-side clear path could put the rows
    # back. With that path gone the capture is dead weight.
    src = _base_source()
    assert "initialRows" not in src


def test_client_comparator_type_reads_are_gone_from_base():
    # th.dataset.type fed only the client comparator (numeric vs
    # text compare inside applySort and its restore call). The
    # server path identifies the column by its index / data-sort
    # key, never by data-type.
    src = _base_source()
    assert "dataset.type" not in src


def test_no_template_holds_the_client_sort_routines():
    # The routines lived only in base.html; after the removal no
    # template may (re)introduce a copy of its own.
    for p in sorted(TEMPLATES_DIR.glob("*.html")):
        src = p.read_text(encoding="utf-8")
        assert "applySort" not in src, p.name
        assert "restoreInitialRows" not in src, p.name


# ------------------------------------------------- server path kept


def test_server_sort_events_are_still_dispatched_from_base():
    src = _base_source()
    for event in (
        "server-sort-change",
        "server-sort-clear",
        "server-sort-restore",
    ):
        assert f"new CustomEvent('{event}'" in src, event


def test_saved_sort_state_still_round_trips_through_the_key_helper():
    src = _base_source()
    assert "function sortStorageKey(" in src
    # #721: saved to the per-table cookie on a header click, read
    # back when the wiring runs, dropped by the clear button. The
    # legacy localStorage state is only read for migration.
    assert "writeSortCookie(table, th.dataset.sort, dir)" in src
    assert "readSortCookie(table)" in src
    assert "clearSavedSort(table)" in src
    assert "localStorage.getItem(sortStorageKey(table)" in src


def test_header_direction_markers_are_still_managed_in_base():
    src = _base_source()
    assert "function markSortHeader(" in src
    assert "function clearSortHeaders(" in src
    # The ▲ / ▼ suffix the shared script appends to the sorted
    # header (and strips again on clear / re-mark).
    assert " ▲" in src
    assert " ▼" in src


def test_clear_button_is_still_built_by_the_shared_script():
    src = _base_source()
    # Built once in the shared script; the pages spell no copy.
    assert src.count("ソートをクリア") == 1
    assert "clearBtn.textContent = 'ソートをクリア'" in src


def test_stripe_visible_rows_is_kept_for_static_tables():
    # stripeVisibleRows is shared with the striping of static
    # tables at the end of the script; removing the sort path
    # must not take it away.
    src = _base_source()
    assert "function stripeVisibleRows(" in src
