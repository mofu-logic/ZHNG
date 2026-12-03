"""Issue #134: 導出の過程（derive_trace）とプレビュー用ヘルパー。

derive_trace は app.core.derivation.derive_state と同じ導出を1行ずつ
追える形にしたもので、参照画面（Issue #134）が各イベントの
適用後の状態とステータスを表示するために使う。導出の土台
（_prepare／_DerivationState／基点日と保留先の判定）は
app.core.derivation に置き、ここから一方向に import する
（app.core.derivation はこのモジュールを import しない）。
削除プレビューの土台となる純粋関数（対象イベントより前の導出、
void のシミュレーション、プレビュー辞書の組み立て）もここに置く。
Issue #199 で app.core.derivation から切り出した。
"""
from datetime import datetime

from app.config import JST
from app.core.derivation import (
    _CORRECTION_KINDS,
    _DerivationState,
    _baseline_dates,
    _defer_target,
    _event_id,
    _is_delta,
    _prepare,
)

def derive_trace(events):
    """derive_state と同じ導出を、表示用の行列として返す（Issue #134）。

    各行は {"event": 元のイベント, "state": 適用後の (株数, 平均取得
    単価) または None, "status": None／"voided"／"absorbed"}。
    並び順・ステータスの規則は tests/test_derivation_trace.py の
    冒頭コメント（仕様）が正。
    """
    events = list(events)
    effective, _voided_ids = _prepare(events)
    merged_by_id = {e.get("id"): e for e in effective}
    baseline_dates = _baseline_dates(effective)
    baseline_date_set = set(baseline_dates)
    winning_baseline_id = _winning_baseline_ids(effective, baseline_dates)
    non_corrections = [
        e for e in events if e.get("kind") not in _CORRECTION_KINDS
    ]
    corrections = [
        e for e in events if e.get("kind") in _CORRECTION_KINDS
    ]
    ordered = _ordered_trace_events(
        non_corrections, merged_by_id, baseline_dates)
    ordered_rows, rows_by_id = _trace_rows(
        ordered, merged_by_id, baseline_dates, baseline_date_set,
        winning_baseline_id)
    return _insert_correction_rows(ordered_rows, rows_by_id, corrections)


def _eff_of(merged_by_id, event):
    return merged_by_id.get(event.get("id"), event)


def _is_absorbed(eff, baseline_dates):
    """実効（非 void）差分が基点に吸収されているか。

    通常差分の absorbed 判定（Issue #134 の確定仕様、2026-12-02):
    発生日以降（同日を含む）に有効な基点がある差分は、すべて基点に
    吸収され、適用後状態を持たない。not_in_baseline の差分は、効く
    基点より後ろに別の基点がある場合だけ吸収される。
    """
    if not _is_delta(eff):
        return False
    on = eff.get("event_date")
    if on is None:
        return False
    target = _defer_target(eff, baseline_dates)
    if target is None:
        return False
    if eff.get("not_in_baseline"):
        return any(d > target for d in baseline_dates)
    return True


def _winning_baseline_ids(effective, baseline_dates):
    """同日の基点は記録順で最後のものだけが適用される。"""
    winning = {}
    for on in baseline_dates:
        day_bases = [
            e for e in effective
            if e.get("kind") == "baseline" and e.get("event_date") == on
        ]
        winning[on] = _event_id(max(day_bases, key=_event_id))
    return winning


def _pending_deferred_deltas(
        non_corrections, merged_by_id, baseline_dates, on, placed):
    """この基点へ保留されていた印つき差分（効く位置＝基点の直後）。"""
    pending = [
        e for e in non_corrections
        if e.get("id") in merged_by_id
        and _is_delta(_eff_of(merged_by_id, e))
        and _eff_of(merged_by_id, e).get("not_in_baseline")
        and _eff_of(merged_by_id, e).get("event_date") is not None
        and _eff_of(merged_by_id, e)["event_date"] <= on
        and _defer_target(_eff_of(merged_by_id, e), baseline_dates) == on
        and e.get("id") not in placed
    ]
    return sorted(
        pending,
        key=lambda e: (_eff_of(merged_by_id, e)["event_date"],
                       _event_id(e)))


def _place_day_events(day, non_corrections, merged_by_id, baseline_dates,
                      on, placed, place):
    """1日分のイベントを基点→保留差分→比率→その他の順に置く。"""
    baselines = sorted(
        (e for e in day if _eff_of(merged_by_id, e).get("kind") == "baseline"),
        key=_event_id)
    for e in baselines:
        place(e)
    for e in _pending_deferred_deltas(
            non_corrections, merged_by_id, baseline_dates, on, placed):
        place(e)
    ratios = sorted(
        (e for e in day if _eff_of(merged_by_id, e).get("kind") == "ratio"),
        key=_event_id)
    for e in ratios:
        if e.get("id") not in placed:
            place(e)
    rest = sorted(
        (e for e in day
         if _eff_of(merged_by_id, e).get("kind") not in ("baseline", "ratio")),
        key=_event_id)
    for e in rest:
        if e.get("id") in placed:
            continue
        eff = _eff_of(merged_by_id, e)
        if (
            e.get("id") in merged_by_id
            and _is_delta(eff)
            and eff.get("not_in_baseline")
        ):
            target = _defer_target(eff, baseline_dates)
            if target is not None and target > on:
                continue  # 効く基点の位置で置く
        place(e)


def _ordered_trace_events(non_corrections, merged_by_id, baseline_dates):
    """表示順（導出の処理順）に並べたイベント列を返す。"""
    ordered = []
    placed = set()

    def place(event):
        ordered.append(event)
        placed.add(event.get("id"))

    legacy = [
        e for e in non_corrections
        if _eff_of(merged_by_id, e).get("event_date") is None
    ]
    for e in sorted(legacy, key=_event_id):
        place(e)
    dated = [
        e for e in non_corrections
        if _eff_of(merged_by_id, e).get("event_date") is not None
    ]
    for on in sorted({_eff_of(merged_by_id, e)["event_date"] for e in dated}):
        day = [
            e for e in dated
            if _eff_of(merged_by_id, e).get("event_date") == on
        ]
        _place_day_events(
            day, non_corrections, merged_by_id, baseline_dates, on,
            placed, place)
    for e in sorted(non_corrections, key=_event_id):
        if e.get("id") not in placed:
            place(e)
    return ordered


def _apply_trace_event(state, eff, baseline_date_set, winning_baseline_id):
    """1イベントを導出状態へ適用し、適用したら True を返す。"""
    on = eff.get("event_date")
    kind = eff.get("kind")
    if on is None:
        return False  # 旧モデルは導出の対象外
    if kind == "baseline":
        if winning_baseline_id.get(on) == _event_id(eff):
            state.apply_baseline(eff)
            return True
        return False
    if kind == "ratio":
        if on not in baseline_date_set:
            state.apply_ratio(eff)
            return True
        return False
    if _is_delta(eff):
        if eff.get("not_in_baseline"):
            # 表示位置がそのまま効く位置（基点の直後／発生日）。
            state.apply_delta(eff)
            return True
        if on in baseline_date_set:
            return False  # 基点のある日は差分は適用されない
        state.apply_delta(eff)
        return True
    return False


def _trace_rows(ordered, merged_by_id, baseline_dates, baseline_date_set,
                winning_baseline_id):
    """導出を回しながら各行の適用後状態とステータスを決める。"""
    state = _DerivationState()
    rows_by_id = {}
    ordered_rows = []
    for event in ordered:
        eid = event.get("id")
        if event.get("voided_at") is not None:
            row = {"event": event, "state": None, "status": "voided"}
            rows_by_id[eid] = row
            ordered_rows.append(row)
            continue
        eff = _eff_of(merged_by_id, event)
        applied = _apply_trace_event(
            state, eff, baseline_date_set, winning_baseline_id)
        if _is_absorbed(eff, baseline_dates):
            row = {"event": event, "state": None, "status": "absorbed"}
        elif applied:
            row = {
                "event": event,
                "state": state.snapshot(),
                "status": None,
            }
        else:
            row = {"event": event, "state": None, "status": None}
        rows_by_id[eid] = row
        ordered_rows.append(row)
    return ordered_rows, rows_by_id


def _insert_correction_rows(ordered_rows, rows_by_id, corrections):
    """訂正行は対象イベントの直後へ差し込む。"""
    result = list(ordered_rows)
    corrections_by_target = {}
    for e in sorted(corrections, key=_event_id):
        corrections_by_target.setdefault(
            e.get("corrects_event_id"), []).append(e)
    for target_id, corrs in corrections_by_target.items():
        corr_rows = [
            {
                "event": e,
                "state": None,
                "status": "voided" if e.get("voided_at") is not None else None,
            }
            for e in corrs
        ]
        target_row = rows_by_id.get(target_id)
        if target_row is None or target_row not in result:
            result.extend(corr_rows)
            continue
        at = result.index(target_row) + 1
        # 同じ対象への訂正が既に差し込まれていれば、その後ろに続ける。
        while at < len(result) and result[at]["event"].get(
                "kind") in _CORRECTION_KINDS and result[at]["event"].get(
                "corrects_event_id") == target_id:
            at += 1
        for i, row in enumerate(corr_rows):
            result.insert(at + i, row)
    return result


def _derived_prefix_before_event(events, target):
    """The events the derivation processes before `target`, in
    list form for derive_state: earlier dates in full, and on the
    target's own date the events processed before it in the
    derivation's order (a day's baseline first, its ratios next in
    id order, then its deltas in id order). A ratio target is
    therefore preceded on its own date only by the baseline and
    the ratios recorded before it, never by that date's deltas; a
    delta target is preceded by the baseline, every ratio and the
    deltas recorded before it. An unrecorded target (id None) sits
    where a newly recorded event of its kind would sit: a ratio
    after that date's existing ratios, a delta after all of that
    date's existing deltas (as if it held the largest id). The
    target itself is excluded; corrections are included when
    their target event is included (the derivation merges them
    into that event, wherever the correction itself is dated)."""
    target_date = target["event_date"]
    target_id = target["id"]
    target_kind = target.get("kind")

    def processed_before(event):
        if target_id is not None and event.get("id") == target_id:
            return False
        on = event.get("event_date")
        if on is None:
            return False
        if on != target_date:
            return on < target_date
        kind = event.get("kind")
        if kind == "baseline":
            return True
        if kind == "ratio":
            if target_kind == "ratio":
                return target_id is None or \
                    (event.get("id") or 0) < target_id
            return True
        if target_kind == "ratio":
            return False
        return target_id is None or (event.get("id") or 0) < target_id

    prefix = []
    included_ids = set()
    for event in events:
        if event.get("kind") in ("correction", "baseline_correction"):
            continue
        if processed_before(event):
            prefix.append(event)
            included_ids.add(event.get("id"))
    for event in events:
        if event.get("kind") in ("correction", "baseline_correction") \
                and event.get("voided_at") is None \
                and event.get("corrects_event_id") in included_ids:
            prefix.append(event)
    return prefix


def _simulated_voided(events, should_void):
    """A copy of `events` with the ones `should_void` selects
    marked voided (in memory only; nothing is written)."""
    return [
        dict(e, voided_at=e.get("voided_at") or datetime.now(JST))
        if should_void(e) else e
        for e in events
    ]


def _delete_preview_dict(before, after):
    return {
        "shares_before": before[0],
        "shares_after": after[0],
        "avg_before": float(before[1]) if before[1] is not None else None,
        "avg_after": float(after[1]) if after[1] is not None else None,
    }
