"""Issue #134: 保有イベント参照画面のための導出トレース（derive_trace）。

仕様（2026-12-02 確定、Issue #134 のコメントに記録済み）:

- web/app/derivation.py に純粋関数 derive_trace(events) を新設する。
  既存の derive_state(events) と同じイベント dict 列を受け取り、
  参照画面の表示用の行列を返す。行は dict で、少なくとも
  元のイベント（id で引けること）、適用後の状態（株数・平均取得
  単価。適用されない行は None）、状態ステータス
  （None／"voided"／"absorbed"）を持つ。
- 並び順: 発生日（event_date）の昇順。同日内は導出と同じ処理順
  （基点→比率→差分、同種内は記録順＝id 昇順）。not_in_baseline の
  差分は効く位置（対象の基点の直後）に置く。訂正
  （correction／baseline_correction）は対象イベントの直後に置く。
  event_date が無い旧モデルのイベントは先頭に id 昇順で置く。
- 適用後の状態: その行まで導出を回した株数・平均取得単価。
  適用されない行（void、absorbed、旧モデル、訂正行）は None。
  訂正行の状態は None とし、訂正の効果は対象行の適用後状態に
  反映される。最後に適用された状態は derive_state の結果と一致。
- ステータス "voided": voided_at が付いたイベント（訂正が void
  された場合もその訂正行が voided）。
- ステータス "absorbed"（画面表示「一覧に反映済み」）: 基点に
  吸収されて現在の保有に効いていない差分。
  - 通常の差分は、発生日以降（同日を含む）に基点があると absorbed。
  - not_in_baseline の差分は、発生日以降で最初の基点の直後に効く。
    その基点より後ろに別の基点がある場合だけ absorbed。
    効く基点が無い場合は absorbed でない。
  - absorbed の差分は適用後状態を持たない（None）。
  - 基点・比率・訂正は absorbed にならない。同日に複数の基点が
    ある場合、導出で勝つのは記録順で最後のものだけ。それ以外の
    基点は適用後状態を持たないがステータスは None。

行 dict のキー名は実装側の選択に委ねられる部分があるため、検証は
id の並び順・各行の適用後状態・ステータスに絞り、キーの読み取りは
想定される別名を許容する形にしてある。

Red の確認（想定）: derive_trace がまだ存在しないため、全テストが
ImportError で失敗する想定。セットアップ由来のエラーではない。
"""
import datetime
from decimal import Decimal

D = Decimal


def jan(day):
    return datetime.date(2026, 1, day)


def ev(event_id, kind, on, **overrides):
    event = {
        "id": event_id,
        "kind": kind,
        "event_date": on,
        "delta_shares": None,
        "price": None,
        "abs_shares": None,
        "abs_avg_price": None,
        "ratio": None,
        "corrects_event_id": None,
        "voided_at": None,
        "not_in_baseline": False,
    }
    event.update(overrides)
    return event


def buy(event_id, on, shares, price, **overrides):
    return ev(event_id, "buy", on, delta_shares=shares,
              price=D(str(price)), **overrides)


def sell(event_id, on, shares, **overrides):
    return ev(event_id, "sell", on, delta_shares=-shares, **overrides)


def baseline(event_id, on, shares, avg_price, **overrides):
    return ev(event_id, "baseline", on, abs_shares=shares,
              abs_avg_price=D(str(avg_price)) if avg_price is not None else None,
              **overrides)


def voided(**overrides):
    overrides["voided_at"] = datetime.datetime(
        2026, 1, 20, tzinfo=datetime.timezone.utc)
    return overrides


# ------------------------------------------------------------ 行の読み取り
# 行 dict の形には過度に依存しない: 元イベントの id、適用後の状態、
# ステータスを取り出すための別名を許容する。


def _row_id(row):
    event = row.get("event")
    if isinstance(event, dict) and event.get("id") is not None:
        return event["id"]
    for key in ("id", "event_id"):
        if row.get(key) is not None:
            return row[key]
    raise AssertionError(f"行からイベント id を引けません: {sorted(row)}")


def _as_state(value):
    if value is None:
        return None
    if isinstance(value, dict):
        shares = value.get("shares")
        avg = value.get("avg_price", value.get("avg"))
        if shares is None:
            return None
        return (shares, avg)
    shares, avg = value[0], value[1]
    if shares is None:
        return None
    return (shares, avg)


def _row_state(row):
    """適用後の状態 (株数, 平均取得単価)。適用されない行は None。"""
    for key in ("state", "applied_state", "after_state",
                "resulting_state", "derived_state", "after"):
        if key in row:
            return _as_state(row[key])
    if "shares" in row and ("avg_price" in row or "avg" in row):
        return _as_state((row.get("shares"),
                          row.get("avg_price", row.get("avg"))))
    if "shares_after" in row:
        return _as_state((row.get("shares_after"),
                          row.get("avg_price_after")))
    raise AssertionError(f"行に適用後の状態がありません: {sorted(row)}")


def _row_status(row):
    for key in ("status", "state_status", "trace_status"):
        if key in row:
            return row[key]
    raise AssertionError(f"行にステータスがありません: {sorted(row)}")


def trace(events):
    from app.core.derivation_trace import derive_trace

    rows = list(derive_trace(events))
    return rows


def ids(rows):
    return [_row_id(r) for r in rows]


def by_id(rows):
    return {_row_id(r): r for r in rows}


def last_applied_state(rows):
    applied = [s for s in (_row_state(r) for r in rows) if s is not None]
    return applied[-1] if applied else (0, None)


# ------------------------------------------------------------ 並び順


def test_trace_empty_events():
    assert trace([]) == []


def test_trace_orders_by_event_date_with_cumulative_state():
    rows = trace([
        buy(2, jan(6), 100, 2000),
        buy(1, jan(5), 100, 1000),
        sell(3, jan(7), 50),
    ])
    assert ids(rows) == [1, 2, 3]
    states = by_id(rows)
    assert _row_state(states[1]) == (100, D("1000"))
    assert _row_state(states[2]) == (200, D("1500"))
    assert _row_state(states[3]) == (150, D("1500"))
    assert all(_row_status(r) is None for r in rows)


def test_trace_same_day_order_is_baseline_ratio_delta():
    # 同日内は導出と同じ処理順（基点→比率→差分、同種内は id 昇順）。
    # 基点のある日は比率・未印の差分は適用されない（差分は absorbed、
    # 比率は absorbed にならず状態だけ None）。
    rows = trace([
        buy(1, jan(5), 100, 1000),
        buy(2, jan(10), 50, 1200),
        ev(3, "ratio", jan(10), ratio=D("2")),
        baseline(4, jan(10), 200, 800),
    ])
    assert ids(rows) == [1, 4, 3, 2]
    states = by_id(rows)
    # 1/5 の買いは基点（1/10）より前の通常差分なので、確定仕様どおり
    # absorbed で適用後状態を持たない。
    assert _row_state(states[1]) is None
    assert _row_status(states[1]) == "absorbed"
    assert _row_state(states[4]) == (200, D("800"))
    assert _row_state(states[3]) is None
    assert _row_status(states[3]) is None
    assert _row_state(states[2]) is None
    assert _row_status(states[2]) == "absorbed"


def test_trace_same_kind_same_day_orders_by_id():
    rows = trace([
        buy(3, jan(5), 10, 1000),
        buy(1, jan(5), 10, 1000),
        buy(2, jan(5), 10, 1000),
    ])
    assert ids(rows) == [1, 2, 3]


def test_trace_not_in_baseline_placed_right_after_its_baseline():
    # 印つき差分は発生日（1/3）ではなく、効く位置（基点の直後）に置く。
    rows = trace([
        buy(1, jan(3), 100, 1500, not_in_baseline=True),
        baseline(2, jan(10), 100, 500),
        sell(3, jan(11), 50),
    ])
    assert ids(rows) == [2, 1, 3]
    states = by_id(rows)
    assert _row_state(states[2]) == (100, D("500"))
    assert _row_state(states[1]) == (200, D("1000"))
    assert _row_status(states[1]) is None
    assert _row_state(states[3]) == (150, D("1000"))


def test_trace_correction_placed_right_after_target():
    rows = trace([
        buy(1, jan(5), 100, 1000),
        buy(2, jan(6), 100, 2000),
        ev(3, "correction", None, price=D("1200"), corrects_event_id=1),
    ])
    assert ids(rows) == [1, 3, 2]


def test_trace_baseline_correction_placed_right_after_baseline():
    rows = trace([
        baseline(1, jan(10), 100, 1000),
        buy(2, jan(11), 50, 1000),
        ev(3, "baseline_correction", None, abs_shares=120,
           corrects_event_id=1),
    ])
    assert ids(rows) == [1, 3, 2]


def test_trace_legacy_events_without_date_come_first_by_id():
    # event_date が無い旧モデルのイベントは先頭に id 昇順で置き、
    # 適用後状態は持たない（導出の対象外）。
    rows = trace([
        buy(3, jan(5), 100, 1000),
        buy(1, None, 10, 500),
        buy(2, None, 20, 500),
    ])
    assert ids(rows) == [1, 2, 3]
    states = by_id(rows)
    assert _row_state(states[1]) is None
    assert _row_state(states[2]) is None
    assert _row_status(states[1]) is None
    assert _row_state(states[3]) == (100, D("1000"))


def test_trace_includes_every_event_exactly_once():
    events = [
        buy(1, jan(3), 100, 1500, not_in_baseline=True),
        baseline(2, jan(10), 100, 500),
        ev(3, "correction", None, price=D("600"), corrects_event_id=2),
        buy(4, jan(11), 50, 1000, **voided()),
        ev(5, "ratio", jan(12), ratio=D("2")),
    ]
    rows = trace(events)
    assert sorted(ids(rows)) == [1, 2, 3, 4, 5]
    assert len(rows) == 5


# ------------------------------------------------------------ 適用後の状態


def test_trace_correction_effect_merges_into_target_state():
    # 訂正行の状態は None。訂正の効果は対象行の適用後状態に反映される。
    rows = trace([
        buy(1, jan(5), 100, 1000),
        buy(2, jan(6), 100, 2000),
        ev(3, "correction", None, price=D("1200"), corrects_event_id=1),
    ])
    states = by_id(rows)
    assert _row_state(states[1]) == (100, D("1200"))
    assert _row_state(states[3]) is None
    assert _row_status(states[3]) is None
    # 対象の訂正後価格で加重平均する: (100*1200 + 100*2000) / 200。
    assert _row_state(states[2]) == (200, D("1600"))


def test_trace_baseline_correction_merges_into_baseline_state():
    rows = trace([
        baseline(1, jan(10), 100, 1000),
        ev(2, "baseline_correction", None, abs_shares=120,
           corrects_event_id=1),
    ])
    states = by_id(rows)
    assert _row_state(states[1]) == (120, D("1000"))
    assert _row_state(states[2]) is None


def test_trace_ratio_reports_applied_state():
    rows = trace([
        buy(1, jan(5), 100, 900),
        ev(2, "ratio", jan(6), ratio=D("3")),
    ])
    states = by_id(rows)
    assert _row_state(states[2]) == (300, D("300"))
    assert _row_status(states[2]) is None


def test_trace_final_state_matches_derive_state():
    from app.core.derivation import derive_state

    scenarios = [
        [buy(1, jan(5), 100, 1000), buy(2, jan(6), 100, 2000),
         sell(3, jan(7), 50)],
        [buy(1, jan(3), 100, 1500), baseline(2, jan(10), 50, 500)],
        [buy(1, jan(3), 100, 1500, not_in_baseline=True),
         baseline(2, jan(10), 100, 500), buy(3, jan(11), 50, 1000)],
        [baseline(1, jan(10), 100, 500),
         ev(2, "baseline_correction", None, abs_shares=120,
            corrects_event_id=1)],
        [buy(1, jan(5), 100, 900), ev(2, "ratio", jan(6), ratio=D("3"))],
        [buy(1, jan(5), 100, 1000, **voided()),
         buy(2, jan(6), 50, 2000)],
        [buy(1, jan(5), 100, 1000), sell(2, jan(6), 100)],
    ]
    for events in scenarios:
        rows = trace(events)
        expected = derive_state(events)
        if expected[0] == 0:
            expected = (0, None)
        assert last_applied_state(rows) == expected, events


# ------------------------------------------------------------ voided


def test_trace_voided_event_is_voided_and_has_no_state():
    rows = trace([
        buy(1, jan(5), 100, 1000, **voided()),
        buy(2, jan(6), 50, 2000),
    ])
    states = by_id(rows)
    assert _row_status(states[1]) == "voided"
    assert _row_state(states[1]) is None
    assert _row_state(states[2]) == (50, D("2000"))
    assert _row_status(states[2]) is None


def test_trace_voided_correction_is_voided_and_does_not_merge():
    rows = trace([
        buy(1, jan(5), 100, 1000),
        ev(2, "correction", None, price=D("1200"), corrects_event_id=1,
           **voided()),
    ])
    states = by_id(rows)
    assert _row_status(states[2]) == "voided"
    assert _row_state(states[2]) is None
    # void された訂正は効かないため、対象の状態は元の価格のまま。
    assert _row_state(states[1]) == (100, D("1000"))


# ------------------------------------------------------------ absorbed


def test_trace_delta_before_baseline_is_absorbed():
    rows = trace([
        buy(1, jan(3), 100, 1500),
        baseline(2, jan(10), 100, 500),
    ])
    states = by_id(rows)
    assert _row_status(states[1]) == "absorbed"
    assert _row_state(states[1]) is None
    assert _row_state(states[2]) == (100, D("500"))
    assert _row_status(states[2]) is None


def test_trace_delta_after_baseline_is_not_absorbed():
    rows = trace([
        baseline(1, jan(10), 100, 500),
        buy(2, jan(11), 100, 1500),
    ])
    states = by_id(rows)
    assert _row_status(states[2]) is None
    assert _row_state(states[2]) == (200, D("1000"))


def test_trace_not_in_baseline_absorbed_only_by_later_baseline():
    # 最初の基点の直後には効くが、後ろに別の基点があるため最終的には
    # 吸収される: ステータスは absorbed で、適用後状態は持たない。
    rows = trace([
        buy(1, jan(3), 100, 1500, not_in_baseline=True),
        baseline(2, jan(10), 100, 500),
        baseline(3, jan(20), 80, 600),
    ])
    states = by_id(rows)
    assert _row_status(states[1]) == "absorbed"
    assert _row_state(states[1]) is None
    assert _row_state(states[2]) == (100, D("500"))
    assert _row_state(states[3]) == (80, D("600"))


def test_trace_not_in_baseline_without_any_baseline_is_not_absorbed():
    rows = trace([
        buy(1, jan(3), 100, 1000, not_in_baseline=True),
        buy(2, jan(5), 100, 2000),
    ])
    states = by_id(rows)
    assert _row_status(states[1]) is None
    assert _row_state(states[1]) == (100, D("1000"))
    assert _row_state(states[2]) == (200, D("1500"))


def test_trace_not_in_baseline_after_last_baseline_is_not_absorbed():
    # 発生日より前にしか基点が無い印つき差分は、発生日にそのまま効く。
    rows = trace([
        baseline(1, jan(5), 100, 500),
        buy(2, jan(10), 100, 1500, not_in_baseline=True),
    ])
    states = by_id(rows)
    assert _row_status(states[2]) is None
    assert _row_state(states[2]) == (200, D("1000"))


def test_trace_baseline_and_ratio_are_never_absorbed():
    rows = trace([
        buy(1, jan(5), 100, 900),
        ev(2, "ratio", jan(6), ratio=D("3")),
        baseline(3, jan(10), 50, 500),
    ])
    states = by_id(rows)
    assert _row_status(states[2]) is None
    assert _row_state(states[2]) == (300, D("300"))
    assert _row_status(states[3]) is None
    assert _row_state(states[3]) == (50, D("500"))


def test_trace_same_day_multiple_baselines_only_last_applies():
    # 同日に複数の基点: 勝つのは記録順で最後のものだけ。それ以外の
    # 基点は適用後状態を持たないが、ステータスは None（absorbed でない）。
    rows = trace([
        baseline(1, jan(10), 100, 500),
        baseline(2, jan(10), 80, 600),
        baseline(3, jan(10), 120, 550),
    ])
    assert ids(rows) == [1, 2, 3]
    states = by_id(rows)
    assert _row_state(states[1]) is None
    assert _row_status(states[1]) is None
    assert _row_state(states[2]) is None
    assert _row_status(states[2]) is None
    assert _row_state(states[3]) == (120, D("550"))
