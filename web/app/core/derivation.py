"""Issue #128: 保有イベント列から保有を導出する再計算。

derive_state は1キー分のイベント dict 列から現在の
(株数, 平均取得単価) を導出する純粋関数。その土台（void の除外と
訂正のマージ、状態遷移、基点日と保留先の判定）をここに置く。
過程の導出（derive_trace）とプレビュー用ヘルパーは
app.core.derivation_trace へ切り出した（Issue #199）。そちらは
このモジュールの土台に一方向に依存し、ここからは import しない。
rebuild_holdings は新モデルイベントを持つキーだけ holdings を
導出結果に合わせて再構築する DB 反映であり、derive_state の
適用として自己完結し（呼び出しはテストのみで、利用側モジュール
からの呼び出しはない）、linkage 側の単一キー再構築（_rebuild_key）
とは別に全キーを対象とするため、ここに残す。
"""
import math
from decimal import Decimal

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
            # メンバー規則 (#114): 保有になった銘柄はマスタに乗る。
            conn.execute(
                "INSERT INTO dividend_benefits(code) VALUES (%s)"
                " ON CONFLICT(code) DO NOTHING",
                (code,),
            )
            # 優待レコード (#605): 保有銘柄は benefits 行を持つ。
            # 初期値は「未設定」（benefit_status の既定値）。
            # 既存行は上書きしない（_rebuild_key と同じ規則）。
            conn.execute(
                "INSERT INTO benefits(code) VALUES (%s)"
                " ON CONFLICT(code) DO NOTHING",
                (code,),
            )
