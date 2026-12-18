"""保有状態（基点）の配置のサービス層。

linkage.py から基点配置とその入口を切り出したモジュール
（Issue #199、PR #205 のレビュー要対応-1 による区切り見直し）。
振る舞いは変えない（純粋な移動）。

基点の配置は、旧モデルの変換（app.core.legacy_linkage の
_convert_legacy_key）と新モデルの共有ヘルパー
（app.core.linkage）の双方を使うため、両モジュールの上位に置く。
依存は baseline_placement → legacy_linkage → linkage と
baseline_placement → linkage の一方向のみで、linkage と
legacy_linkage はこのモジュールを import しない
（循環 import は生じない）。

関数は接続済みの conn を受け取り、呼び出し側がコミットする。
"""

from datetime import datetime

from app.config import JST
from app.core.derivation import derive_state
from app.core.legacy_linkage import _convert_legacy_key
from app.core.linkage import (
    _KEY_WHERE,
    _has_legacy_events,
    _holding_row_key,
    _key_events,
    _rebuild_key,
    _record_baseline_event,
)


def _place_baseline_on_key(conn, *, key, shares, avg_price,
                           event_date=None, source_type="manual"):
    """Place a baseline carrying the absolute state
    (shares, avg_price) on one key and re-derive its holding row:
    a legacy event list on the key is converted to the new model
    first, so the baseline sits on the converted deltas. Shared by
    direct registration (create_holding) and alignment
    (align_holding), the two 130c entry points that set a key's
    absolute state, and by the CSV import (131a), which passes its
    own baseline date and source_type "import".

    A baseline is the state at the end of its day (spec section
    2), so deltas dated on or before the baseline's date are
    included in it. A delta still marked not_in_baseline would
    otherwise be deferred by the derivation to this new baseline
    and applied right after it, double-counting a delta the
    stated absolute state already reflects. Clear the mark on the
    key's live (not voided) marked events dated on or before the
    baseline's date before placing the baseline; the events
    themselves (delta, date, price) stay as recorded history.
    Deltas dated after the baseline's date and voided events keep
    their mark."""
    on = event_date or datetime.now(JST).date()
    if _has_legacy_events(conn, *key):
        _convert_legacy_key(conn, key=key)
    conn.execute(
        "UPDATE holding_events SET not_in_baseline = FALSE"
        f" WHERE {_KEY_WHERE}"
        " AND voided_at IS NULL AND not_in_baseline"
        " AND event_date IS NOT NULL AND event_date <= %s",
        (*key, on),
    )
    _record_baseline_event(
        conn, code=key[0], account_type=key[1], broker=key[2],
        shares=shares, avg_price=avg_price, source_type=source_type,
        event_date=on)
    _rebuild_key(conn, *key)


def apply_import_baseline(conn, *, code, account_type, broker,
                          shares, avg_price, event_date):
    """Place one import row as a baseline on its key (spec 3.5):
    the row's absolute state (shares, avg_price) dated
    `event_date`, recorded with source_type "import". Returns the
    key's share count just before the baseline is placed (the
    holding row's count, or the count derived from the key's
    events when the key has no row), for the import summary's
    discrepancy report."""
    key = (code, account_type, broker)
    holding = _holding_row_key(conn, *key)
    if holding is not None:
        before_shares = holding["shares"]
    else:
        before_shares = derive_state(_key_events(conn, *key))[0]
    _place_baseline_on_key(
        conn, key=key, shares=shares, avg_price=avg_price,
        event_date=event_date, source_type="import")
    return before_shares


def create_holding(conn, *, code, broker, account_type,
                   avg_price, shares):
    """Register a holding directly (the cover for initial
    registration and for trades that left no history). Since 130c
    the registration is recorded as a baseline event dated today
    carrying the registered absolute values (source_type
    "manual"), after any legacy event list of the key is converted
    to the new model; the holding row itself is re-derived, so
    registering over an existing key replaces it with the
    registered values instead of summing. Returns the re-derived
    holding row, or None when the registered state is 0 shares
    (no holding row remains). The key carries the broker the
    registration is scoped to (Issue #520: a manual add always
    names a registered broker, so it never creates a broker-less
    key). The caller has already made sure the stock master
    knows the code and the broker is registered."""
    key = (code, account_type, broker)
    _place_baseline_on_key(
        conn, key=key, shares=shares, avg_price=avg_price)
    return _holding_row_key(conn, *key)


def align_holding(conn, holding_id, *, shares, avg_price):
    """Align a holding to the actual state (spec 3.4): place a
    baseline event dated today (JST) carrying the given absolute
    values on the holding's key (code, account_type, broker) and
    re-derive the holding. A legacy event list on the key is
    converted to the new model first, so the baseline sits on the
    converted deltas and later deletions of those trades cannot
    correct the baseline away. Aligning to 0 shares removes the
    holding row (the baseline's average price is stored as NULL).
    Returns 'not_found' or 'ok'."""
    row = conn.execute(
        "SELECT * FROM holdings WHERE id = %s", (holding_id,)
    ).fetchone()
    if row is None:
        return "not_found"
    key = (row["code"], row["account_type"], row["broker"])
    _place_baseline_on_key(
        conn, key=key, shares=shares, avg_price=avg_price)
    return "ok"
