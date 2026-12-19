"""1株配当の年次系列化と配当履歴の節の整形（Issue #523）。

有報1件の経営指標等の表には当期＋過去4期の5年窓があるため、
書類ごとの窓（dividend_window）を文脈側で繋いで系列にする。
重なる年度は新しい有報を優先し、それより前は重なり年度の
年間配当の比率（株式分割の調整水準）の中央値で調整して繋ぐ。
比率の材料が無い場合は、水準を確認できないためそれ以前の
年度を系列に含めない。無配年の「－」は0と断定せず、行なしと
区別する。配当の行がどの窓にも無い銘柄（REIT等）は空の系列。

年度の同一性は期末日の完全一致ではなく（年・月）で判定する。
2月決算ではうるう年の期末が2月29日、その前後の年が2月28日
のため、日付で重ねると同じ年度が28日と29日の2行に重複する。
表示する決算期は、同じ（年・月）の中で最も遅い日付（実期末日。
うるう年は29日）を優先する。
"""

import calendar
from datetime import date
from decimal import ROUND_HALF_UP, Decimal
from statistics import median

from app.edinet_financial_items import DIVIDEND_ITEM_KEYS

_ANNUAL, _INTERIM = DIVIDEND_ITEM_KEYS


def build_dividend_history(annual):
    """annual 期間dict列の5年窓を繋いだ配当系列を古い順に返す。

    各要素は period_end・年間配当・中間配当・absent_items・
    source（値を供給した有報）を持つ。旧キャッシュ（窓自体が
    無い期間）は窓の供給元にせず、配当の行がどの窓にも無い
    場合は空listを返す。
    """
    windows = [
        period for period in sorted(
            annual or [], key=lambda p: p["period_end"])
        if period.get("dividend_window")]
    if not any(item not in entry["absent_items"]
               for period in windows
               for entry in period["dividend_window"]
               for item in DIVIDEND_ITEM_KEYS):
        return []
    history = {}
    for period in reversed(windows):
        entries = {}
        for entry in period["dividend_window"]:
            period_end = _shift_years(period["period_end"],
                                      entry["years_ago"])
            entries[(period_end.year, period_end.month)] = (
                period_end, entry)
        ratio = 1.0 if not history else _overlap_ratio(history, entries)
        if ratio is None:
            continue
        for key in sorted(entries):
            period_end, entry = entries[key]
            _merge_entry(history, key, period_end, entry, ratio,
                         period["source"])
    return [history[key] for key in sorted(history)]


def _shift_years(period_end, years_ago):
    year = period_end.year - years_ago
    day = min(period_end.day, calendar.monthrange(year,
                                                 period_end.month)[1])
    return date(year, period_end.month, day)


def _overlap_ratio(history, entries):
    """重なり年度の年間配当の比率（新しい値÷古い値）の中央値。

    無配（「－」）・行なし・0の年度は比率の材料にしない。
    材料が1つも無ければ None。
    """
    ratios = []
    for key, (_period_end, entry) in entries.items():
        current = history.get(key)
        if current is None:
            continue
        new = _present_value(current, _ANNUAL)
        old = _present_value(entry, _ANNUAL)
        if new and old:
            ratios.append(new / old)
    return median(ratios) if ratios else None


def _present_value(entry, item):
    if item in entry["absent_items"]:
        return None
    return entry[item]


def _adjusted(entry, item, ratio):
    value = entry[item]
    return value * ratio if value is not None else None


def _merge_entry(history, key, period_end, entry, ratio, source):
    """窓の1年度分を系列へ入れる。新しい有報の値を優先し、
    行なしの項目だけ古い有報の調整済みの値で補う。「－」は
    無配として確定し、古い値で上書きしない。決算期は同じ
    （年・月）の中で最も遅い日付を残す（うるう年の2月29日を
    2月28日の推定日で上書きしない）。"""
    if key not in history:
        merged = {"period_end": period_end, "absent_items": [],
                  "source": source}
        for item in DIVIDEND_ITEM_KEYS:
            if item in entry["absent_items"]:
                merged[item] = None
                merged["absent_items"].append(item)
            else:
                merged[item] = _adjusted(entry, item, ratio)
        history[key] = merged
        return
    merged = history[key]
    if period_end > merged["period_end"]:
        merged["period_end"] = period_end
    filled = []
    for item in DIVIDEND_ITEM_KEYS:
        if item in merged["absent_items"] \
                and item not in entry["absent_items"]:
            merged[item] = _adjusted(entry, item, ratio)
            merged["absent_items"].remove(item)
            filled.append(item)
    # 出典は年間配当の値を供給した有報のもの。年間が行なしの
    # まま中間だけ補われた年度は中間を供給した有報のもの。
    if _ANNUAL in filled or (_ANNUAL in merged["absent_items"]
                             and _INTERIM in filled):
        merged["source"] = source


def format_dividend_history(annual):
    """配当履歴の小節（見出し付きの行列）を返す純粋関数。

    旧キャッシュで窓自体が無い場合は不足として明示し、対象外と
    断定しない。配当の行が無い銘柄（REIT等）は表を出さず
    対象外である旨を明示する。
    """
    lines = ["", "## 配当履歴", ""]
    if not any(period.get("dividend_window") for period in annual):
        lines.append(
            "配当履歴のデータが不足しています（旧形式の"
            "キャッシュのため、再抽出が必要です）。"
            "推測で補わないでください。")
        return lines
    history = build_dividend_history(annual)
    if not history:
        lines.append(
            "この銘柄は配当の行が無いため配当履歴の対象外です"
            "（REIT等、様式が異なる銘柄）。")
        return lines
    lines += [
        "| 決算期 | 年間配当（特別配当込み、円） | 中間配当（円）"
        " | 出典 |",
        "|---|---|---|---|",
    ]
    for entry in history:
        lines.append(
            f"| {entry['period_end'].isoformat()} "
            f"| {_value_text(entry, _ANNUAL)} "
            f"| {_value_text(entry, _INTERIM)} "
            f"| {_source_text(entry['source'])} |")
    lines += [
        "",
        "注記: 年間配当は特別配当込みです。「－」は無配（行が"
        "あって値が示されていない）で、0と断定しません。"
        "株式分割を跨ぐ年度は、重なる年度の比率で調整し直近の"
        "水準に合わせています。四半期配当の会社では、中間配当の"
        "意味が異なる場合があります。出典はEDINETの"
        "有価証券報告書です。",
    ]
    return lines


def _value_text(entry, item):
    if item in entry["absent_items"]:
        return "行なし"
    value = entry[item]
    if value is None:
        return "－"
    # 配当は円銭単位の値のため、比率調整で生じた長い小数は
    # 小数2桁へ丸めて表示する（実在しない精度を示さない）。
    rounded = Decimal(str(value)).quantize(
        Decimal("0.01"), rounding=ROUND_HALF_UP)
    return f"{rounded.normalize():,f}"


def _source_text(source):
    submit = source.get("submit_datetime")
    submit_text = submit.date().isoformat() if submit else "不明"
    description = source.get("doc_description") or "有価証券報告書"
    return f"{description}（提出日 {submit_text}）"
