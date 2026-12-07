"""No native browser dialogs: everything goes through showDialog.

Issue #94: two call sites still used the browser's native dialogs
while the rest of the UI already used the built-in showDialog
(base.html: "Modern modal dialog (replaces alert/confirm)"):

- The history screen's delete confirmation used the native
  confirm(). The other three confirmations (holding delete on the
  dashboard, history cancel, candidate delete) already ask
  through showDialog, gated by the confirm_dialogs_enabled
  setting. The delete confirmation takes the same shape: when
  the setting is on, await showDialog({title, message, okText:
  '削除する', cancelText: 'キャンセル', danger: true}) and stop
  unless it resolves true; when the setting is off, the delete
  runs immediately. The question wording stays
  "この{購入|売却}履歴を削除しますか？".
- apiJson (base.html) reported failures with the native alert(),
  while successes are reported with showDialog -- the failure
  was the odd one out. The failure branch now shows the same
  composed message (failMsg + '（' + status + '）') through
  showDialog, and still throws: every caller relies on the
  rejection to stop its success path.

Hooks fixed by this spec:

- No template calls the native alert / confirm / prompt.
- The history delete handler confirms through showDialog before
  it issues the DELETE, in the same gated shape as the history
  cancel handler next to it.
- apiJson's failure branch calls showDialog with the failure
  message and keeps the throw.

One existing file pins the previous behaviour and must be revised
together with the implementation:
- tests/test_confirm_dialogs_setting.py
  (test_history_delete_consults_flag asserts the native confirm
  stays, and the module docstring describes the history delete
  as using it).
"""
import re
from pathlib import Path

import pytest
from conftest import seed_settings, seed_stock_holding

REPO_ROOT = Path(__file__).resolve().parent.parent
TEMPLATES_DIR = REPO_ROOT / "web" / "app" / "templates"

TEMPLATE_FILES = sorted(TEMPLATES_DIR.glob("*.html"))

# A native dialog call: the bare function name invoked directly.
# Case-sensitive, so CONFIRM_DIALOGS_ENABLED never matches, and
# the showDialog comment "replaces alert/confirm" has no call.
NATIVE_DIALOG_CALL = re.compile(r"\b(?:alert|confirm|prompt)\s*\(")


# ------------------------------------------- no native dialogs anywhere

@pytest.mark.parametrize(
    "path", TEMPLATE_FILES, ids=[p.name for p in TEMPLATE_FILES]
)
def test_no_native_dialog_calls_in_templates(path):
    text = path.read_text(encoding="utf-8")
    assert not NATIVE_DIALOG_CALL.search(text)


# ------------------------------------------------------ history (/orders-and-stock-events)

def _history_delete_handler(page):
    start = page.index("closest('[data-del]')")
    end = page.index("const tabs", start)
    return page[start:end]


def test_history_delete_confirms_via_show_dialog(client, db):
    seed_settings(db)
    seed_stock_holding(db)
    js = _history_delete_handler(client.get("/orders-and-stock-events").text)
    # The confirmation is asked through showDialog, before the
    # DELETE is issued -- not with the native confirm.
    assert "confirm(" not in js
    assert "showDialog({" in js
    assert js.index("showDialog({") < js.index("apiJson('DELETE'")


def test_history_delete_confirmation_shape(client, db):
    seed_settings(db)
    seed_stock_holding(db)
    js = _history_delete_handler(client.get("/orders-and-stock-events").text)
    # Same gated shape as the other three confirmations: the
    # setting decides, the dialog is awaited, a negative answer
    # stops the operation, and a delete asks as a danger action.
    # Issue #295: confirm_dialogs_enabled was abolished; the flow is
    # always enabled (enabled: true).
    assert "CONFIRM_DIALOGS_ENABLED" not in js
    assert re.search(r"enabled:\s*true\b", js)
    assert "await showDialog({" in js
    assert "runDeleteFlow({" in js
    assert "の削除" in js
    assert "を削除しますか？" in js
    assert "okText: '削除する'" in js
    assert "cancelText: 'キャンセル'" in js
    assert "danger: true" in js


# ------------------------------------------------------------ apiJson

def _api_json(page):
    start = page.index("async function apiJson")
    return page[start:start + 800]


def test_api_json_failure_shows_dialog(client, db):
    seed_settings(db)
    seed_stock_holding(db)
    js = _api_json(client.get("/orders-and-stock-events").text)
    # The failure branch reports through showDialog, not the
    # native alert.
    assert "alert(" not in js
    failure_branch = js[js.index("if (!r.ok)"):]
    assert "showDialog" in failure_branch


def test_api_json_failure_message_and_throw_kept(client, db):
    seed_settings(db)
    seed_stock_holding(db)
    js = _api_json(client.get("/orders-and-stock-events").text)
    # The composed message (the caller's failMsg plus the HTTP
    # status) and the throw both stay: callers rely on the
    # rejection to stop their success path.
    assert "failMsg" in js
    assert "r.status" in js
    assert "throw new Error" in js
