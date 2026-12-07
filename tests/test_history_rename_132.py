"""Issue #132: 「売買履歴」から「取引履歴」への改名と履歴ページのタブ構造。

Agreed spec (2026-12-02, user-confirmed; this file is the executable
form of it, written before the implementation exists):

1. Rename (display wording only): the sidebar label 「売買履歴」
   becomes 「取引履歴」 (and, in the later rename covered by
   test_orders_events_rename.py, 「注文と株式イベント」). The two
   notes on the settings page and the API (OpenAPI) description
   follow the same rename.
2. The settings note for the confirmation-dialog switch is brought
   in line with reality. The operations that actually show a
   confirmation dialog when confirm_dialogs_enabled is on are the
   four kinds: cancelling an order on the transaction-history page,
   deleting a history row on the transaction-history page, deleting
   a purchase candidate, and deleting a broker. Deleting a holding
   was removed in #130 and must not be mentioned.
3. Tab structure on /orders-and-stock-events: the tabs are the
   three parallel views 「買い注文」 / 「売り注文」 / 「株式イベント」
   (the 売買 top-level tab and the 購入履歴／売却履歴 sub-tabs from
   #132 were replaced by this structure in the later rename).
   The default tab is 「買い注文」. The 「株式イベント」 tab
   contains the empty state: 「株式イベントはまだありません。」
   plus the explanation
   「株式分割・併合、移管などの記録がここに入ります。」, and its
   panel is hidden initially (display:none).
4. DESIGN.md section 12 gains definitions for
   「注文と株式イベント」 (「取引履歴」 in #132, renamed later),
   「株式イベント」 and 「保有イベント」, and no 「売買履歴」
   remains anywhere in DESIGN.md (the existing definitions in
   section 12 and the mention in section 6 are renamed too).

JS tab switching itself is not unit-tested; the HTML structure
(tab buttons, panels, initial visibility) pins the behaviour.

Red / Green against the pre-change code:

- Red: the sidebar rename, the tabs and the stock-event
  panel, the settings notes, the OpenAPI description, and the
  DESIGN.md terminology.
- Green (regression pin, already true today and kept so): the
  current buy/sale tables stay on /orders-and-stock-events.
"""
import re
from pathlib import Path

from conftest import seed_settings

REPO_ROOT = Path(__file__).resolve().parent.parent
DESIGN_MD = REPO_ROOT / "DESIGN.md"


def _tab_button(page, label):
    """Return the match for a .tab button whose text is exactly label."""
    return re.search(
        r'<button[^>]*class="[^"]*\btab\b[^"]*"[^>]*>\s*'
        + re.escape(label)
        + r"\s*</button>",
        page,
    )


def _confirm_dialog_note(page):
    """Extract the settings note that explains the dialog switch."""
    idx = page.find("確認ダイアログを表示します")
    assert idx != -1, "確認ダイアログの説明文が設定画面にありません"
    start = page.rfind('<div class="note">', 0, idx)
    end = page.find("</div>", idx)
    assert start != -1 and end != -1
    return page[start:end]


# --- (a) sidebar rename -------------------------------------------------


def test_sidebar_on_history_page_uses_orders_and_stock_events(client, db):
    seed_settings(db)
    page = client.get("/orders-and-stock-events").text
    assert '<span class="side-label">注文と株式イベント</span>' in page
    assert "売買履歴" not in page


def test_sidebar_on_settings_page_uses_orders_and_stock_events(client, db):
    seed_settings(db)
    page = client.get("/settings").text
    assert '<span class="side-label">注文と株式イベント</span>' in page
    assert "売買履歴" not in page


# --- API description rename ----------------------------------------------


def test_openapi_description_uses_orders_and_stock_events(client, db):
    doc = client.get("/openapi.json").json()
    desc = doc["info"]["description"]
    assert "注文と株式イベント" in desc
    assert "売買履歴" not in desc


# --- (b) top-level tabs and the stock-event panel -------------------------


def test_history_page_has_top_level_tabs(client, db):
    seed_settings(db)
    page = client.get("/orders-and-stock-events").text
    for label in ("買い注文", "売り注文", "株式イベント"):
        assert _tab_button(page, label), f"タブ「{label}」がありません"
    # The three tabs sit in buy / sell / stock-events order
    # (compare the tab buttons themselves: the sidebar label also
    # contains 「株式イベント」).
    positions = [_tab_button(page, label).start()
                 for label in ("買い注文", "売り注文", "株式イベント")]
    assert positions == sorted(positions)


def test_history_stock_events_panel_hidden_with_empty_state(client, db):
    seed_settings(db)
    page = client.get("/orders-and-stock-events").text
    assert "株式イベントはまだありません。" in page
    assert "株式分割・併合、移管などの記録がここに入ります。" in page
    # The panel holding the empty state starts hidden: the opening
    # tag that wraps it (within the text just before the message)
    # carries display:none, like the existing panel-sell does.
    idx = page.index("株式イベントはまだありません。")
    before = page[max(0, idx - 1500):idx]
    assert re.search(r"display\s*:\s*none", before), (
        "株式イベントのパネルが初期状態で非表示になっていません"
    )


# --- (c) regression pin: the current history content stays ----------------


def test_history_page_keeps_buy_and_sell_tabs(client, db):
    seed_settings(db)
    page = client.get("/orders-and-stock-events").text
    assert _tab_button(page, "買い注文")
    assert _tab_button(page, "売り注文")
    assert 'id="panel-buy"' in page
    assert 'id="panel-sell"' in page
    assert 'id="panel-stock-events"' in page
    assert 'id="buys"' in page
    assert 'id="sales"' in page


# --- (d) settings notes ----------------------------------------------------


def test_settings_confirm_dialog_note_matches_actual_operations(client, db):
    seed_settings(db)
    page = client.get("/settings").text
    note = _confirm_dialog_note(page)
    # The four operations that actually ask for confirmation.
    assert "注文と株式イベント" in note
    assert "取消" in note
    assert "購入候補の削除" in note
    assert "証券会社の削除" in note
    # Deleting a history row is one of the four; the note covers
    # deletion on the transaction-history page as well as cancel.
    assert "削除" in note
    # Holding deletion was removed in #130 and must not be claimed.
    assert "保有の削除" not in note
    assert "保有の削除" not in page
    assert "売買履歴" not in note


def test_settings_broker_note_uses_orders_and_stock_events(client, db):
    seed_settings(db)
    page = client.get("/settings").text
    assert "注文と株式イベントや保有で使う" in page
    assert "売買履歴や保有で使う" not in page


# --- (e) DESIGN.md terminology ----------------------------------------------


def test_design_md_defines_terms_and_has_no_old_name():
    text = DESIGN_MD.read_text(encoding="utf-8")
    assert "売買履歴" not in text
    section12 = text[text.index("## 12. 用語"):]
    for term in ("注文と株式イベント", "株式イベント", "保有イベント"):
        assert term in section12, f"DESIGN.md 第12節に「{term}」の定義がありません"
