"""Issue #128: 保有イベント列から保有を導出する再計算。

derive_state は1キー分のイベント dict 列から現在の
(株数, 平均取得単価) を導出する純粋関数。
derive_trace は同じ導出を1行ずつ追える形にしたもので、参照画面
（Issue #134）が各イベントの適用後の状態とステータスを表示する
ために使う。両者は訂正のマージと状態遷移を共有する。
rebuild_holdings は新モデルイベントを持つキーだけ holdings を再構築する。
削除プレビューの土台となる純粋関数（対象イベントより前の導出、
void のシミュレーション、プレビュー辞書の組み立て）もここに置く。
"""
import math
from datetime import datetime
from decimal import Decimal

from app.config import JST

_CORRECTION_KINDS = {"correction", "baseline_correction"}
_MERGE_FIELDS = (
    "event_date",
    "delta_shares",
    "price",
    "abs_shares",
    "abs_avg_price",
    "ratio",
    "ratio_from",
    "ratio_to",
)


def _dec(value):
    if value is None or isinstance(value, Decimal):
        return value
    return Decimal(str(value))


def _event_id(event):
    return event.get("id") or 0


def _prepare(events):
    """void の除外と訂正のマージを行った実効イベント列を返す。

    戻り値は (effective, voided_ids) 。effective は void された
    イベントと訂正行を含まず、訂正対象のイベントには最新の
    （id が最大の）非 void 訂正の非 None 項目がマージされている。
    derive_state と derive_trace で導出の意味論を共有するための
    共通処理。
    """
    events = list(events)
    voided_ids = {e.get("id") for e in events if e.get("voided_at") is not None}

    # 対象を指す訂正のうち最新の id だけが、項目ごとに置き換える。
    latest_correction = {}
    for e in events:
        if e.get("kind") not in _CORRECTION_KINDS:
            continue
        if e.get("voided_at") is not None:
            continue
        target = e.get("corrects_event_id")
        if target is None or target in voided_ids:
            continue
        prev = latest_correction.get(target)
        if prev is None or _event_id(e) > _event_id(prev):
            latest_correction[target] = e

    effective = []
    for e in events:
        if e.get("voided_at") is not None:
            continue
        if e.get("kind") in _CORRECTION_KINDS:
            continue
        merged = dict(e)
        corr = latest_correction.get(e.get("id"))
        if corr is not None:
            for field in _MERGE_FIELDS:
                if corr.get(field) is not None:
                    merged[field] = corr.get(field)
            if corr.get("not_in_baseline"):
                merged["not_in_baseline"] = True
        effective.append(merged)
    return effective, voided_ids


class _DerivationState:
    """導出途中の (株数, 平均取得単価) と、その状態遷移。"""

    def __init__(self):
        self.shares = 0
        self.avg = None

    def snapshot(self):
        return (self.shares, self.avg)

    def apply_baseline(self, e):
        base_shares = e.get("abs_shares") or 0
        self.shares = base_shares
        self.avg = _dec(e.get("abs_avg_price")) if base_shares != 0 else None

    def apply_delta(self, e):
        delta = e.get("delta_shares")
        if not delta:
            return
        price = _dec(e.get("price"))
        if delta > 0 and price is not None:
            if self.shares == 0:
                self.shares = delta
                self.avg = price
            else:
                total = (
                    Decimal(self.shares) * self.avg
                    if self.avg is not None else Decimal(0)
                )
                new_shares = self.shares + delta
                if new_shares == 0:
                    self.shares, self.avg = 0, None
                else:
                    self.avg = (
                        total + Decimal(delta) * price
                    ) / Decimal(new_shares)
                    self.shares = new_shares
        elif delta > 0:
            self.shares = self.shares + delta
        else:
            new_shares = self.shares + delta
            if new_shares == 0:
                self.shares, self.avg = 0, None
            else:
                self.shares = new_shares

    def apply_ratio(self, e):
        if self.shares == 0:
            return
        ratio_from = e.get("ratio_from")
        ratio_to = e.get("ratio_to")
        if ratio_from is not None and ratio_to is not None:
            # 倍率を分数として整数演算で正確に求める（Decimal の商では
            # 循環小数になる比率で株数が誤って 0 になるため）。
            new_shares = (self.shares * ratio_to) // ratio_from
            if new_shares == 0:
                self.shares, self.avg = 0, None
            else:
                self.shares = new_shares
                if self.avg is not None:
                    self.avg = self.avg * _dec(ratio_from) / _dec(ratio_to)
            return
        ratio = _dec(e.get("ratio"))
        if ratio is None:
            return
        new_shares = math.floor(Decimal(self.shares) * ratio)
        if new_shares == 0:
            self.shares, self.avg = 0, None
        else:
            self.shares = new_shares
            if self.avg is not None:
                self.avg = self.avg / ratio


def _baseline_dates(effective):
    return sorted(
        {e["event_date"] for e in effective
         if e.get("kind") == "baseline" and e.get("event_date") is not None}
    )


def _defer_target(event, baseline_dates):
    """not_in_baseline の差分が効く基点日（発生日以降で最初の基点）。

    基点が無ければ None（発生日にそのまま効く）。
    """
    on = event.get("event_date")
    if on is None:
        return None
    for d in baseline_dates:
        if d >= on:
            return d
    return None


def _is_delta(event):
    return (
        event.get("kind") not in ("baseline", "ratio")
        and event.get("delta_shares") is not None
    )


def derive_state(events):
    effective, _voided_ids = _prepare(events)
    baseline_dates = _baseline_dates(effective)

    state = _DerivationState()

    by_date = {}
    for e in effective:
        if e.get("event_date") is not None:
            by_date.setdefault(e["event_date"], []).append(e)

    # 基点へ保留される印つき差分は日付ループの前に1回だけ抜き出す
    # （基点日のたびに effective 全体を走査しない）。
    deferred = [
        e for e in effective
        if _is_delta(e)
        and e.get("not_in_baseline")
    ]

    for on in sorted(by_date):
        day = by_date[on]
        baselines = [e for e in day if e.get("kind") == "baseline"]
        if baselines:
            base = max(baselines, key=_event_id)
            state.apply_baseline(base)
            # この基点へ保留されていた印つき差分と、同日の印つき差分が
            # 基点の直後に効く。
            pending = [
                e for e in deferred
                if e.get("event_date") is not None and e["event_date"] <= on
                and _defer_target(e, baseline_dates) == on
            ]
            for e in sorted(pending, key=lambda e: (e["event_date"], _event_id(e))):
                state.apply_delta(e)
            continue
        # 比率は同日の差分より先に適用する（変換後の単位で差分が効く）。
        for e in sorted((e for e in day if e.get("kind") == "ratio"),
                        key=_event_id):
            state.apply_ratio(e)
        for e in sorted(day, key=_event_id):
            if e.get("kind") == "ratio" or e.get("delta_shares") is None:
                continue
            if e.get("not_in_baseline"):
                target = _defer_target(e, baseline_dates)
                if target is not None and target > on:
                    continue  # 後ろの基点の直後まで保留する
            state.apply_delta(e)

    shares, avg = state.snapshot()
    if shares == 0:
        avg = None
    return (shares, avg)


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

    def eff_of(event):
        return merged_by_id.get(event.get("id"), event)

    # 通常差分の absorbed 判定（Issue #134 の確定仕様、2026-12-02）:
    # 発生日以降（同日を含む）に有効な基点がある差分は、すべて基点に
    # 吸収され、適用後状態を持たない。not_in_baseline の差分は、効く
    # 基点より後ろに別の基点がある場合だけ吸収される（absorbed_of 内）。
    def absorbed_of(e):
        """実効（非 void）差分が基点に吸収されているか。"""
        if not _is_delta(e):
            return False
        on = e.get("event_date")
        if on is None:
            return False
        target = _defer_target(e, baseline_dates)
        if target is None:
            return False
        if e.get("not_in_baseline"):
            return any(d > target for d in baseline_dates)
        return True

    # 同日の基点は記録順で最後のものだけが適用される。
    winning_baseline_id = {}
    for on in baseline_dates:
        day_bases = [
            e for e in effective
            if e.get("kind") == "baseline" and e.get("event_date") == on
        ]
        winning_baseline_id[on] = _event_id(max(day_bases, key=_event_id))

    non_corrections = [
        e for e in events if e.get("kind") not in _CORRECTION_KINDS
    ]
    corrections = [
        e for e in events if e.get("kind") in _CORRECTION_KINDS
    ]

    # ---- 表示順（導出の処理順）に並べる
    ordered = []
    placed = set()

    def place(event):
        ordered.append(event)
        placed.add(event.get("id"))

    legacy = [
        e for e in non_corrections if eff_of(e).get("event_date") is None
    ]
    for e in sorted(legacy, key=_event_id):
        place(e)

    dated = [
        e for e in non_corrections if eff_of(e).get("event_date") is not None
    ]
    for on in sorted({eff_of(e)["event_date"] for e in dated}):
        day = [e for e in dated if eff_of(e).get("event_date") == on]
        baselines = sorted(
            (e for e in day if eff_of(e).get("kind") == "baseline"),
            key=_event_id)
        for e in baselines:
            place(e)
        # この基点へ保留されていた印つき差分（効く位置＝基点の直後）。
        pending = [
            e for e in non_corrections
            if e.get("id") in merged_by_id
            and _is_delta(eff_of(e))
            and eff_of(e).get("not_in_baseline")
            and eff_of(e).get("event_date") is not None
            and eff_of(e)["event_date"] <= on
            and _defer_target(eff_of(e), baseline_dates) == on
            and e.get("id") not in placed
        ]
        for e in sorted(
                pending,
                key=lambda e: (eff_of(e)["event_date"], _event_id(e))):
            place(e)
        ratios = sorted(
            (e for e in day if eff_of(e).get("kind") == "ratio"),
            key=_event_id)
        for e in ratios:
            if e.get("id") not in placed:
                place(e)
        rest = sorted(
            (e for e in day if eff_of(e).get("kind") not in ("baseline", "ratio")),
            key=_event_id)
        for e in rest:
            if e.get("id") in placed:
                continue
            eff = eff_of(e)
            if (
                e.get("id") in merged_by_id
                and _is_delta(eff)
                and eff.get("not_in_baseline")
            ):
                target = _defer_target(eff, baseline_dates)
                if target is not None and target > on:
                    continue  # 効く基点の位置で置く
            place(e)
    for e in sorted(non_corrections, key=_event_id):
        if e.get("id") not in placed:
            place(e)

    # ---- 導出を回しながら各行の適用後状態とステータスを決める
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
        eff = eff_of(event)
        on = eff.get("event_date")
        kind = eff.get("kind")
        applied = False
        if on is None:
            applied = False  # 旧モデルは導出の対象外
        elif kind == "baseline":
            if winning_baseline_id.get(on) == _event_id(eff):
                state.apply_baseline(eff)
                applied = True
        elif kind == "ratio":
            if on not in baseline_date_set:
                state.apply_ratio(eff)
                applied = True
        elif _is_delta(eff):
            if eff.get("not_in_baseline"):
                # 表示位置がそのまま効く位置（基点の直後／発生日）。
                state.apply_delta(eff)
                applied = True
            elif on in baseline_date_set:
                applied = False  # 基点のある日は差分は適用されない
            else:
                state.apply_delta(eff)
                applied = True
        if absorbed_of(eff):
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

    # ---- 訂正行は対象イベントの直後へ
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


_EVENT_COLUMNS = (
    "id, kind, event_date, delta_shares, price, abs_shares,"
    " abs_avg_price, ratio, ratio_from, ratio_to, corrects_event_id,"
    " voided_at, not_in_baseline"
)


def _row_to_event(row):
    if isinstance(row, dict):
        return dict(row)
    keys = [c.strip() for c in _EVENT_COLUMNS.split(",")]
    return dict(zip(keys, row))


# holdings / holding_events のキー（銘柄×口座区分×証券会社）の一致条件。
_KEY_WHERE = (
    "code = %s AND account_type = %s AND broker IS NOT DISTINCT FROM %s"
)


def _row_to_key(row):
    if isinstance(row, dict):
        return (row["code"], row["account_type"], row["broker"])
    return (row[0], row[1], row[2])


def rebuild_holdings(conn):
    """新モデルイベント（event_date が NULL でないもの）を持つキーだけ
    holdings を導出結果に合わせて再構築する。"""
    key_rows = conn.execute(
        "SELECT DISTINCT code, account_type, broker FROM holding_events"
        " WHERE event_date IS NOT NULL"
    ).fetchall()
    keys = [_row_to_key(row) for row in key_rows]
    for code, account_type, broker in keys:
        rows = conn.execute(
            f"SELECT {_EVENT_COLUMNS} FROM holding_events"
            f" WHERE {_KEY_WHERE} ORDER BY id",
            (code, account_type, broker),
        ).fetchall()
        shares, avg = derive_state([_row_to_event(r) for r in rows])
        if shares == 0:
            conn.execute(
                f"DELETE FROM holdings WHERE {_KEY_WHERE}",
                (code, account_type, broker),
            )
        else:
            cur = conn.execute(
                "UPDATE holdings SET avg_price = %s, shares = %s"
                f" WHERE {_KEY_WHERE}",
                (avg, shares, code, account_type, broker),
            )
            if cur.rowcount == 0:
                conn.execute(
                    "INSERT INTO holdings(code, account_type, broker,"
                    " avg_price, shares) VALUES (%s, %s, %s, %s, %s)",
                    (code, account_type, broker, avg, shares),
                )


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
