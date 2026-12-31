"""セグメント別外部売上の文脈小節の整形（Issue #950）。

蓄積（#942、#976）はメンバーキー（英字）・日本語名（取れた
場合）・外部売上を持つ。名前が無いセグメントはメンバーキーの
まま示す旨を明示したうえで、直近年度と
前年度の構成（金額と、合計に対する構成比をプログラムで計算）を
出す。開示が無い期間は単一セグメントと断定せず、旧形式で未抽出の
場合は不足として明示する。推測で補わない。
"""
from decimal import Decimal

_KIND_LABELS = {"other": "その他", "reconciling": "調整額"}


def format_segment_composition(annual):
    """年度系列（古い順）から直近2年度分の小節の行列を返す。"""
    lines = ["", "## セグメント別外部売上", ""]
    periods = list(annual or [])[-2:]
    if not periods:
        lines.append(
            "セグメント別外部売上のデータが不足しています。"
            "推測で補わないでください。")
        return lines
    lines.append(
        "セグメント名は開示書類の日本語名です。名前が取れない"
        "セグメントはメンバーキー（英字）のまま示します。"
        "「その他」「調整額」は区分の呼称です。構成比は外部売上"
        "合計に対する割合をプログラムで計算しています。")
    for period in periods:
        lines += ["", *_period_lines(period)]
    return lines


def _period_lines(period):
    end = period.get("period_end")
    end_text = end.isoformat() if end else "不明"
    heading = f"### {end_text}期末"
    if "segment_sales" not in period:
        return [heading, "",
                "セグメント別外部売上は未抽出のため不足しています"
                "（旧形式のキャッシュのため再抽出が必要です）。"
                "推測で補わないでください。"]
    segment = period.get("segment_sales") or {}
    segments = segment.get("segments") or []
    if not segments:
        return [heading, "",
                "セグメント別外部売上の開示がありません"
                "（単一セグメントとは断定できません）。"
                "推測で補わないでください。"]
    total = segment.get("total_external_sales")
    lines = [heading, "",
             "| セグメント | 外部売上（百万円） | 構成比 |",
             "|---|---|---|"]
    for entry in segments:
        lines.append(
            f"| {_name(entry)} | {_amount(entry)} "
            f"| {_share(entry, total)} |")
    if total is not None:
        lines.append(f"| 合計 | {_millions(total)} | 100.0% |")
    return lines


def _name(entry):
    label = _KIND_LABELS.get(entry.get("kind"))
    if label:
        return label
    name = entry.get("name") or entry.get("member_key") or "－"
    return str(name).replace("|", "｜")


def _amount(entry):
    value = entry.get("external_sales")
    return "－" if value is None else _millions(value)


def _share(entry, total):
    value = entry.get("external_sales")
    if value is None or not total:
        return "－"
    return f"{value / total * 100:.1f}%"


def _millions(value):
    amount = (Decimal(str(value)) / Decimal(1_000_000)).normalize()
    return f"{amount:,f}"
