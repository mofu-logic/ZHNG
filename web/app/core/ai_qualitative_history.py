"""有報の定性情報4件の文脈小節の整形（Issue #541）。

履歴（edinet_qualitative_history の get_cached_series 形）から、
項目ごとに最新有報（対象期間が最も新しく、同一期間では提出
日時が最も新しい書類）の分だけを「配当政策」「事業の内容」
「大株主・所有者別状況」「経営方針・中期計画」の小節として
出典付きで出す純粋関数のみを置く。最新有報に無い項目は古い
書類で補わず対象外と明示し、履歴自体が無い場合は対象外と
断定せず不足として明示する。どちらも推測で補わない旨を含む。
"""

from datetime import date, datetime
from decimal import Decimal

# 経営方針の長さ上限（字）。検証4社の経営方針は1,716〜5,719字
# で、4,000字なら大半をそのまま渡しつつ最長級の膨らみだけを
# 抑えられる。他の文面は最長でも事業の内容2,160字程度で、
# 定性情報全体でも文脈を圧迫しないため上限で切らない。
BUSINESS_POLICY_MAX_CHARS = 4000

_SECTIONS = (
    ("## 配当政策", ("dividend_policy",)),
    ("## 事業の内容", ("business_description",)),
    ("## 大株主・所有者別状況",
     ("major_shareholders", "shareholding_by_category")),
    ("## 経営方針・中期計画", ("business_policy",)),
)

_MISSING_LINE = (
    "定性情報のデータが不足しています（旧形式のキャッシュのため、"
    "再抽出が必要です）。推測で補わないでください。")


def format_qualitative_history(history):
    """定性情報の小節（見出し付きの行列）を返す純粋関数。"""
    lines = []
    for heading, keys in _SECTIONS:
        lines += ["", heading, ""]
        if not history:
            lines.append(_MISSING_LINE)
        elif len(keys) == 1:
            lines += _text_section(history, keys[0])
        else:
            lines += _major_section(history)
    return lines


def _latest(history, item_key):
    """項目の最新有報分。無ければ None。"""
    entries = [entry for entry in history
               if entry.get("item_key") == item_key]
    if not entries:
        return None
    return max(entries, key=lambda entry: (
        entry.get("period_end") or date.min,
        _submit_key(entry)))


def _submit_key(entry):
    submit = (entry.get("source") or {}).get("submit_datetime")
    if isinstance(submit, datetime):
        return submit
    if isinstance(submit, date):
        return datetime(submit.year, submit.month, submit.day)
    return datetime.min


def _source_line(entry):
    source = entry.get("source") or {}
    submit = source.get("submit_datetime")
    if isinstance(submit, datetime):
        submit_text = submit.date().isoformat()
    elif submit:
        submit_text = submit.isoformat()
    else:
        submit_text = "不明"
    description = source.get("doc_description") or "有価証券報告書"
    return f"出典: {description}（提出日 {submit_text}）"


def _absent_line(label):
    return (f"{label}は最新有報に無いため対象外です。"
            "推測で補わないでください。")


def _text_section(history, item_key):
    entry = _latest(history, item_key)
    if entry is None:
        return [_MISSING_LINE]
    if not entry.get("text"):
        return [_absent_line("この項目"), "", _source_line(entry)]
    text = entry["text"]
    lines = []
    if item_key == "business_policy" \
            and len(text) > BUSINESS_POLICY_MAX_CHARS:
        lines.append(text[:BUSINESS_POLICY_MAX_CHARS])
        lines.append(
            f"（経営方針は長いため先頭{BUSINESS_POLICY_MAX_CHARS:,}字"
            "までで切り捨てています。）")
    else:
        lines.append(text)
    lines += ["", _source_line(entry)]
    return lines


def _major_section(history):
    major = _latest(history, "major_shareholders")
    category = _latest(history, "shareholding_by_category")
    if major is None and category is None:
        return [_MISSING_LINE]
    lines = []
    lines += _major_lines(major)
    lines.append("")
    if category is None:
        lines.append(_MISSING_LINE)
    elif category.get("text"):
        lines.append(category["text"])
    else:
        lines.append(_absent_line("所有者別状況"))
    sources = []
    for entry in (major, category):
        if entry is not None:
            line = _source_line(entry)
            if line not in sources:
                sources.append(line)
    lines += ["", *sources]
    return lines


def _major_lines(major):
    if major is None:
        return [_MISSING_LINE]
    holders = sorted(major.get("shareholders") or [],
                     key=lambda holder: holder.get("rank") or 0)
    if holders:
        lines = ["| 順位 | 名称 | 所有株式数 | 割合 |",
                 "|---|---|---|---|"]
        for holder in holders[:10]:
            lines.append(
                f"| {holder.get('rank')} "
                f"| {_name_text(holder.get('name'))} "
                f"| {_shares_text(holder.get('shares'))} "
                f"| {_ratio_text(holder.get('shareholding_ratio'))} |")
        return lines
    if major.get("text"):
        return [major["text"]]
    return [_absent_line("大株主の状況")]


def _name_text(name):
    if not name:
        return "－"
    return str(name).replace("|", "｜")


def _shares_text(shares):
    if shares is None:
        return "－"
    return f"{Decimal(str(shares)).normalize():,f}"


def _ratio_text(ratio):
    if ratio is None:
        return "－"
    return f"{ratio * 100:.2f}%"
