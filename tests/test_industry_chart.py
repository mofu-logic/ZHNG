"""Industry breakdown chart on /summary （業種別比率グラフ）.

Agreed spec (Issue #103, agreed 2026-11-29): the summary page shows
ONE horizontal bar chart of the current holdings broken down by
industry (stocks.industry), on the evaluation-value basis only:

- Each bar is one industry, and the bar is split into one segment
  per held stock (a stacked horizontal bar). Industries are ordered
  by total evaluation value, descending (as before); inside a bar,
  the segments are ordered by the stock's evaluation value,
  descending, left to right.
- The axis labels carry the industry name, the number of stocks and
  the industry's share of the total evaluation value with one
  decimal, in the form 「業種名 N銘柄 P%」 (e.g. 「小売業 8銘柄
  5.8%」). The heading keeps the form 「評価額ベース（合計 ¥…）」.
- Segment colors derive from the industry's fixed color (the
  canonical-position rule of services.industry_colors, unchanged):
  the largest segment takes the industry's base color and the
  following segments take progressively lighter shades of it.
  Segment borders are white lines. There is no legend.
- The chart area is about twice as wide as before and scrolls
  horizontally when it does not fit.
- Tooltips show the stock's name and code, its evaluation value and
  its share of the total evaluation value.
- The old count-basis chart (銘柄数ベース） is gone: no heading,
  no canvas and no data for it.

Tooltip title addendum (agreed 2026-11-29):
- The tooltip's first line (its title) is the axis label plus the
  industry's total evaluation value, in the form
  「業種名 N銘柄 P% ¥x,xxx,xxx」 (yen sign, comma-separated, no
  fraction). The tooltip body (「銘柄名（コード）: 評価額 (全体比%)」)
  is unchanged, and the axis labels themselves keep the form
  「業種名 N銘柄 P%」 with no yen amount: only the tooltip title
  changes.
- The industry total shown in the title has exactly one source:
  the server-side per-industry total (the "value" of
  services.industry_breakdown), embedded in the page and read by
  the title callback. The JavaScript must not rebuild an industry
  total by adding up that industry's segments.

Yen amount format addendum (agreed 2026-11-29):
- Amounts on this chart are shown in the form 「¥x,xxx,xxx」
  (yen sign immediately before the amount, comma-separated, no
  fraction). This applies to the tooltip body as well as to the
  title: the body becomes
  「銘柄名（コード）: ¥評価額 (全体比%)」.
- The numeric ticks of the value (x) axis use the same form:
  the x scale's ticks carry a callback that formats each tick
  value as 「¥x,xxx,xxx」.
- Nothing else changes: the y-axis labels stay
  「業種名 N銘柄 P%」 with no yen amount, and the
  tooltip title keeps the form added by the previous addendum.

Heading and tooltip order addendum (agreed 2026-11-29):
- The chart heading changes from
  「評価額ベース（合計 ¥x,xxx,xxx）」 to
  「{総銘柄数}銘柄 評価額合計： ¥x,xxx,xxx」 (e.g.
  「69銘柄 評価額合計： ¥36,489,170」): the total number of
  stocks, then 「評価額合計」, a full-width colon 「：」 plus
  one half-width space, then the total evaluation value in the
  usual yen form. The total stock count is the server-side
  count of the chart's stocks (the sum of the per-industry
  counts of services.industry_breakdown; under the holding-row
  addendum below that is the number of holding rows), and the
  total value is the same
  server-side total as before. This supersedes the heading
  form in the original spec above.
- The tooltip title's order is unified with the tooltip body
  (amount first, then percentage): the title changes from
  「業種名 N銘柄 P% ¥x,xxx,xxx」 to
  「業種名 N銘柄 ¥x,xxx,xxx (P%)」 (e.g.
  「銀行業 1銘柄 ¥3,830,400 (10.5%)」), with the percentage in
  half-width parentheses. This supersedes the title form in
  the tooltip title addendum above. The tooltip body
  「銘柄名（コード）: ¥評価額 (全体比%)」 is unchanged.
- The industry total in the title keeps exactly one source:
  the server-side per-industry total embedded in the page
  (totals_json etc.); the JavaScript must not rebuild it by
  adding up segments.
- Nothing else changes: the axis labels stay
  「業種名 N銘柄 P%」, the x-axis ticks keep the yen form,
  and the price-less stocks note is unchanged.

Holding-row unit addendum (agreed 2026-11-29):
- The unit of a stock in this chart changes from the code
  (accounts summed) to the holding row (code x account type).
  services.industry_breakdown's "stocks" carries one dict per
  holding row, with keys "code", "name", "value" and
  "account_type": value is that row's shares x latest price
  (accounts are NOT summed). The industry "value" is still the
  sum over all rows, and "count" is now the number of holding
  rows, not the number of distinct codes.
- Ordering: rows of the same code sit next to each other.
  Codes are ordered by their total value (the sum of the
  code's rows) descending, and rows inside one code are
  ordered by their own value descending.
- The heading's total stock count (industry_chart
  ["total_count"]) is now the total number of holding rows:
  the computation (the sum of the per-industry counts) is the
  same, only the meaning of "count" changed.
- The tooltip body becomes
  「銘柄名 (銘柄コード)： 口座区分： ¥金額 (割合%)」
  (e.g. 「テイ・エス テック (7313)： NISA： ¥1,234,567 (1.2%)」):
  half-width parentheses around the code, a full-width colon
  plus one half-width space as the separator, the segment's
  account type, and the row's share of the total evaluation
  value with one decimal in half-width parentheses. The
  segments embedded by main.py carry "account_type" too.
- Unchanged: the price-less note still counts distinct codes,
  the tooltip title (first line) is unchanged, and the axis
  labels are unchanged apart from the count now meaning rows.

Rules carried over from the previous spec (Issue #73):
- Only currently held codes count.
- A held code whose industry has not been fetched yet (NULL) is
  grouped under 「未分類」.
- A held code with no fetched price contributes 0 to the value and
  still counts as one stock (it appears in the breakdown as a
  zero-value stock and in the label's stock count). Because such a
  code is effectively invisible on the chart, the chart carries a
  note when at least one held code has no price: it says that some
  stocks are not reflected in the chart because their price has not
  been fetched, with the number of such stocks (distinct codes).
  With no price-less code, no note is shown.
- (Superseded by the holding-row addendum above: the same code
  held in two accounts is now two holding rows; only the
  industry total still sums both accounts' shares.)
- Industry names are normalized to the official TSE names through
  an explicit alias table before aggregation (「情報・通信」 ->
  「情報・通信業」, 「証券業」 -> 「証券、商品先物取引業」); the
  fetched value 「REIT銘柄一覧」 becomes the app's own category
  「REIT」.
- Small industries are not grouped into 「その他」.

Data contracts defined by these tests:
- services.industry_breakdown(conn) returns one row per industry
  as a dict with keys "industry", "value" and "count" (count is
  now the number of holding rows) plus "stocks": the industry's
  holding rows, one dict per holding row with keys "code",
  "name", "value" and "account_type" (that row's latest price x
  shares; 0 when no price has been fetched), ordered by code
  total descending with rows of one code adjacent, ordered by
  their own value descending inside the code.
- services.industry_shades(base_color, count) returns ``count``
  hex colors: a deterministic shade sequence for one industry's
  segments. The first color is the base color itself (the darkest)
  and each following color is strictly lighter than the previous
  one, so the sequence is monotonic. Asking for more shades does
  not change the first color.
- The summary page embeds the segment data as JSON objects with
  keys "industry", "code", "name", "value", "account_type" and
  "color" (the
  segment's shade), in bar order (industry value descending, then
  segment value descending), so the tooltip can show each stock.

The price store is deliberately not pinned down: the seeds put the
same price into price_points (latest row) and daily_snapshots
(latest close), so the tests verify the arithmetic of "latest price
x shares" whichever store the implementation reads.
"""
import colorsys
import json
import re

from app import services

UNCLASSIFIED = "未分類"
REIT = "REIT"
SECTION_HEADING = "業種別比率"

# DESIGN.md section 7: the 10 categorical colors for industry shares.
PALETTE = [
    "#20304d", "#38557f", "#4a7fb5", "#7ba7cc", "#2e8b8b",
    "#66a03c", "#d99a2b", "#b0562f", "#7a5fa0", "#71809a",
]

# The TSE 33 industries in their official order: the head of the
# canonical order that fixes each industry's bar color by position.
TSE_INDUSTRIES = [
    "水産・農林業", "鉱業", "建設業", "食料品", "繊維製品",
    "パルプ・紙", "化学", "医薬品", "石油・石炭製品", "ゴム製品",
    "ガラス・土石製品", "鉄鋼", "非鉄金属", "金属製品", "機械",
    "電気機器", "輸送用機器", "精密機器", "その他製品", "電気・ガス業",
    "陸運業", "海運業", "空運業", "倉庫・運輸関連業", "情報・通信業",
    "卸売業", "小売業", "銀行業", "証券、商品先物取引業", "保険業",
    "その他金融業", "不動産業", "サービス業",
]


def _expected_color(industry, unlisted=()):
    """The fixed base color of an industry under the canonical mapping."""
    base = len(TSE_INDUSTRIES)
    if industry in TSE_INDUSTRIES:
        position = TSE_INDUSTRIES.index(industry)
    elif industry == REIT:
        position = base
    elif industry == UNCLASSIFIED:
        position = base + 1 + len(unlisted)
    else:
        position = base + 1 + sorted(unlisted).index(industry)
    return PALETTE[position % len(PALETTE)]


def _seed_holding(db, code, name="テスト銘柄", industry=None, price=None,
                  shares=100, account_type="特定"):
    db.execute(
        "INSERT INTO stocks(code, name, market, industry)"
        " VALUES (%s, %s, '東証', %s)",
        (code, name, industry),
    )
    db.execute(
        "INSERT INTO holdings(code, account_type, avg_price, shares)"
        " VALUES (%s, %s, 500, %s)",
        (code, account_type, shares),
    )
    if price is not None:
        db.execute(
            "INSERT INTO price_points(code, captured_at, price)"
            " VALUES (%s, now(), %s)",
            (code, price),
        )
        db.execute(
            "INSERT INTO daily_snapshots(code, snap_date, close_price,"
            " prev_close) VALUES (%s, CURRENT_DATE, %s, %s)",
            (code, price, price),
        )
    db.commit()


def _seed_price(db, code, price):
    db.execute(
        "INSERT INTO price_points(code, captured_at, price)"
        " VALUES (%s, now(), %s)",
        (code, price),
    )
    db.execute(
        "INSERT INTO daily_snapshots(code, snap_date, close_price,"
        " prev_close) VALUES (%s, CURRENT_DATE, %s, %s)",
        (code, price, price),
    )


def _as_map(rows):
    return {r["industry"]: (float(r["value"]), r["count"]) for r in rows}


def _seed_summary_scenario(db):
    _seed_holding(db, "1001", name="銘柄1001", industry="情報・通信業",
                  price=1000, shares=100)
    _seed_holding(db, "1002", name="銘柄1002", industry="情報・通信業",
                  price=2000, shares=50)
    _seed_holding(db, "2001", name="銘柄2001", industry="銀行業",
                  price=500, shares=300)
    _seed_holding(db, "3001", name="銘柄3001", industry=None,
                  price=800, shares=100)
    _seed_holding(db, "4001", name="銘柄4001", industry="サービス業",
                  price=None, shares=100)


def _section(body):
    assert SECTION_HEADING in body
    return body[body.index(SECTION_HEADING):]


_HEX_COLOR = re.compile(r"^#[0-9a-fA-F]{6}$")
_LABEL_SUFFIX = re.compile(r"\s+\d+銘柄\s+\d+\.\d+%$")


def _json_values(text):
    """Every JSON array/object embedded in the text, parsed."""
    values = []
    decoder = json.JSONDecoder()
    for m in re.finditer(r"[\[{]", text):
        try:
            value, _ = decoder.raw_decode(text[m.start():])
        except ValueError:
            continue
        values.append(value)
    return values


def _json_arrays(text):
    arrays = []
    for m in re.finditer(r"\[[^\[\]]*\]", text):
        try:
            value = json.loads(m.group(0))
        except ValueError:
            continue
        if isinstance(value, list) and value:
            arrays.append(value)
    return arrays


def _label_arrays(section):
    """The chart's label arrays, exactly as embedded."""
    return [
        a for a in _json_arrays(section)
        if all(isinstance(v, str) for v in a)
        and not all(_HEX_COLOR.match(v) for v in a)
    ]


def _label_sequences(section):
    """Per-chart industry name sequences, label suffixes stripped."""
    return [
        [_LABEL_SUFFIX.sub("", v) for v in a]
        for a in _label_arrays(section)
    ]


def _segments(section):
    """The embedded stock segments, in embedded (bar) order.

    A segment is a JSON object carrying at least the industry, the
    stock's code, name and evaluation value, and its shade color.
    """
    found = []

    def walk(value):
        if isinstance(value, dict):
            if {"industry", "code", "name", "value", "color"} <= set(value):
                found.append(value)
            for v in value.values():
                walk(v)
        elif isinstance(value, list):
            for v in value:
                walk(v)

    for value in _json_values(section):
        walk(value)
    # The same JSON may be reachable from several start offsets.
    unique = []
    for seg in found:
        if seg not in unique:
            unique.append(seg)
    return unique


def _segments_by_industry(section):
    grouped = {}
    for seg in _segments(section):
        grouped.setdefault(seg["industry"], []).append(seg)
    return grouped


def _industry_script(section):
    """The script block that builds the industry chart."""
    chart_at = section.index("new Chart")
    script = section[section.rfind("<script", 0, chart_at):]
    return script[:script.index("</script>")]


def _lightness(hex_color):
    r, g, b = (int(hex_color[i:i + 2], 16) / 255 for i in (1, 3, 5))
    return colorsys.rgb_to_hls(r, g, b)[1]


# --- Aggregation ------------------------------------------------------


def test_breakdown_by_value_and_count(db):
    _seed_summary_scenario(db)

    got = _as_map(services.industry_breakdown(db))

    assert got == {
        "情報・通信業": (200000.0, 2),  # 1000x100 + 2000x50
        "銀行業": (150000.0, 1),        # 500x300
        UNCLASSIFIED: (80000.0, 1),     # industry not fetched yet
        # Price not fetched yet: value 0, still counts as one stock.
        "サービス業": (0.0, 1),
    }


def test_breakdown_rows_ordered_by_value_descending(db):
    _seed_summary_scenario(db)

    rows = services.industry_breakdown(db)

    assert [r["industry"] for r in rows] == [
        "情報・通信業", "銀行業", UNCLASSIFIED, "サービス業",
    ]


def test_breakdown_includes_stock_details_sorted_by_value(db):
    # Each industry row carries its stocks (code, name, value),
    # largest first, so the chart can stack one segment per stock.
    _seed_holding(db, "1001", name="小さい銘柄", industry="情報・通信業",
                  price=100, shares=100)   # 10000
    _seed_holding(db, "1002", name="大きい銘柄", industry="情報・通信業",
                  price=2000, shares=100)  # 200000
    _seed_holding(db, "1003", name="中くらい銘柄", industry="情報・通信業",
                  price=500, shares=100)   # 50000
    _seed_holding(db, "2001", name="銀行銘柄", industry="銀行業",
                  price=500, shares=300)   # 150000

    rows = {r["industry"]: r for r in services.industry_breakdown(db)}

    stocks = rows["情報・通信業"]["stocks"]
    assert [(s["code"], s["name"], float(s["value"]), s["account_type"])
            for s in stocks] == [
        ("1002", "大きい銘柄", 200000.0, "特定"),
        ("1003", "中くらい銘柄", 50000.0, "特定"),
        ("1001", "小さい銘柄", 10000.0, "特定"),
    ]
    bank = rows["銀行業"]["stocks"]
    assert [(s["code"], s["name"], float(s["value"]), s["account_type"])
            for s in bank] == [
        ("2001", "銀行銘柄", 150000.0, "特定"),
    ]
    # The stock values add up to the industry total.
    for row in rows.values():
        assert sum(float(s["value"]) for s in row["stocks"]) == float(
            row["value"])
        assert len(row["stocks"]) == row["count"]


def test_breakdown_stock_details_split_two_accounts(db):
    # The same code in two accounts is NOT merged: it comes back
    # as one stock row per holding row (code x account type),
    # each carrying its account_type and its own value (that
    # row's shares x latest price), ordered by row value
    # descending inside the code. The industry total still sums
    # both rows.
    _seed_holding(db, "1001", name="銀行銘柄", industry="銀行業",
                  price=1000, shares=100, account_type="特定")
    db.execute(
        "INSERT INTO holdings(code, account_type, avg_price, shares)"
        " VALUES ('1001', 'NISA', 900, 50)"
    )
    db.commit()

    rows = services.industry_breakdown(db)

    assert len(rows) == 1
    assert float(rows[0]["value"]) == 150000.0
    assert rows[0]["count"] == 2
    stocks = rows[0]["stocks"]
    assert [(s["code"], s["account_type"], float(s["value"]))
            for s in stocks] == [
        ("1001", "特定", 100000.0),
        ("1001", "NISA", 50000.0),
    ]


def test_breakdown_stock_details_include_price_less_stock_at_zero(db):
    _seed_holding(db, "1001", name="価格あり銘柄", industry="銀行業",
                  price=1000, shares=100)
    _seed_holding(db, "4001", name="価格なし銘柄", industry="銀行業",
                  price=None, shares=100)

    rows = services.industry_breakdown(db)

    stocks = rows[0]["stocks"]
    assert [(s["code"], float(s["value"])) for s in stocks] == [
        ("1001", 100000.0),
        ("4001", 0.0),
    ]


def test_breakdown_same_code_two_accounts_counts_rows(db):
    _seed_holding(db, "1001", industry="銀行業", price=1000, shares=100,
                  account_type="特定")
    db.execute(
        "INSERT INTO holdings(code, account_type, avg_price, shares)"
        " VALUES ('1001', 'NISA', 900, 50)"
    )
    db.commit()

    got = _as_map(services.industry_breakdown(db))

    # Value sums both accounts (100 + 50 shares); the count is
    # the number of holding rows (2), not distinct codes (1).
    assert got == {"銀行業": (150000.0, 2)}


def test_breakdown_stock_rows_grouped_by_code_total(db):
    # Rows of the same code sit next to each other. Codes are
    # ordered by the code's total value (sum of its rows)
    # descending -- not by individual row value -- and rows
    # inside one code are ordered by their own value descending.
    # 1001 totals 110000 (60000 + 50000), so it leads even though
    # 1003's single row (105000) beats each of 1001's rows alone;
    # a plain row-value sort would put 1003 first.
    _seed_holding(db, "1001", name="銘柄1001", industry="情報・通信業",
                  price=1000, shares=60, account_type="特定")  # 60000
    db.execute(
        "INSERT INTO holdings(code, account_type, avg_price, shares)"
        " VALUES ('1001', 'NISA', 900, 50)"
    )
    db.commit()
    _seed_holding(db, "1002", name="銘柄1002", industry="情報・通信業",
                  price=1000, shares=100)  # 100000
    _seed_holding(db, "1003", name="銘柄1003", industry="情報・通信業",
                  price=1000, shares=105)  # 105000

    rows = services.industry_breakdown(db)

    assert len(rows) == 1
    assert rows[0]["count"] == 4
    assert float(rows[0]["value"]) == 315000.0
    stocks = rows[0]["stocks"]
    assert [(s["code"], s["account_type"], float(s["value"]))
            for s in stocks] == [
        ("1001", "特定", 60000.0),
        ("1001", "NISA", 50000.0),
        ("1003", "特定", 105000.0),
        ("1002", "特定", 100000.0),
    ]


def test_breakdown_uses_latest_price(db):
    _seed_holding(db, "1001", industry="銀行業", price=None, shares=100)
    # An older fetch at 900 and the latest fetch at 1200, in both stores.
    db.execute(
        "INSERT INTO price_points(code, captured_at, price)"
        " VALUES ('1001', now() - interval '1 day', 900)"
    )
    db.execute(
        "INSERT INTO price_points(code, captured_at, price)"
        " VALUES ('1001', now(), 1200)"
    )
    db.execute(
        "INSERT INTO daily_snapshots(code, snap_date, close_price,"
        " prev_close) VALUES ('1001', CURRENT_DATE - 1, 900, 900)"
    )
    db.execute(
        "INSERT INTO daily_snapshots(code, snap_date, close_price,"
        " prev_close) VALUES ('1001', CURRENT_DATE, 1200, 900)"
    )
    db.commit()

    got = _as_map(services.industry_breakdown(db))

    assert got == {"銀行業": (120000.0, 1)}


def test_breakdown_excludes_codes_not_held(db):
    _seed_holding(db, "1001", industry="銀行業", price=1000, shares=100)
    # A purchase candidate: priced and classified, but not held.
    db.execute(
        "INSERT INTO stocks(code, name, market, industry)"
        " VALUES ('2001', '候補銘柄', '東証', '情報・通信業')"
    )
    db.execute("INSERT INTO candidates(code) VALUES ('2001')")
    _seed_price(db, "2001", 3000)
    db.commit()

    got = _as_map(services.industry_breakdown(db))

    assert got == {"銀行業": (100000.0, 1)}


def test_breakdown_empty_when_no_holdings(db):
    db.execute(
        "INSERT INTO stocks(code, name, market, industry)"
        " VALUES ('1001', 'テスト銘柄', '東証', '銀行業')"
    )
    db.commit()

    assert services.industry_breakdown(db) == []


def test_breakdown_normalizes_industry_aliases(db):
    # 「情報・通信」 and 「証券業」 are fetched variants of the
    # official TSE names; after normalization they merge with codes
    # already carrying the official name.
    _seed_holding(db, "1001", industry="情報・通信業", price=1000, shares=100)
    _seed_holding(db, "1002", industry="情報・通信", price=2000, shares=50)
    _seed_holding(db, "2001", industry="証券業", price=500, shares=100)
    _seed_holding(db, "2002", industry="証券、商品先物取引業", price=100,
                  shares=100)

    got = _as_map(services.industry_breakdown(db))

    assert got == {
        "情報・通信業": (200000.0, 2),        # 1000x100 + 2000x50
        "証券、商品先物取引業": (60000.0, 2),  # 500x100 + 100x100
    }


def test_breakdown_reit_is_its_own_industry(db):
    # The fetched value 「REIT銘柄一覧」 becomes the app's own
    # category 「REIT」; it is not folded into 「未分類」, which is
    # only for codes whose industry has not been fetched.
    _seed_holding(db, "1001", industry="REIT銘柄一覧", price=1000, shares=100)
    _seed_holding(db, "2001", industry=None, price=800, shares=100)

    got = _as_map(services.industry_breakdown(db))

    assert got == {
        REIT: (100000.0, 1),
        UNCLASSIFIED: (80000.0, 1),
    }


# --- Shade sequences ----------------------------------------------------


def test_shades_start_from_base_color():
    base = _expected_color("銀行業")

    shades = services.industry_shades(base, 3)

    assert len(shades) == 3
    # The first (largest) segment takes the industry's base color.
    assert shades[0].lower() == base.lower()


def test_shades_are_deterministic_and_monotonic():
    base = _expected_color("情報・通信業")

    first = services.industry_shades(base, 4)
    second = services.industry_shades(base, 4)

    # Same input, same sequence.
    assert first == second
    assert all(_HEX_COLOR.match(c) for c in first)
    # Segments are distinguishable and get strictly lighter, so the
    # sequence is monotonic away from the darkest base color.
    assert len(set(c.lower() for c in first)) == 4
    lightness = [_lightness(c) for c in first]
    assert lightness == sorted(lightness)
    assert len(set(lightness)) == 4


def test_shades_first_color_stable_when_count_changes():
    base = _expected_color("銀行業")

    assert services.industry_shades(base, 1) == [base] or \
        services.industry_shades(base, 1)[0].lower() == base.lower()
    for n in (2, 3, 5):
        assert services.industry_shades(base, n)[0].lower() == base.lower()
        assert len(services.industry_shades(base, n)) == n


def test_shades_zero_count_is_empty():
    assert services.industry_shades(_expected_color("銀行業"), 0) == []


# --- Summary page -----------------------------------------------------


def test_summary_has_industry_section_at_the_end(client, db):
    _seed_summary_scenario(db)

    r = client.get("/summary")

    assert r.status_code == 200
    assert SECTION_HEADING in r.text
    # The section is the last one on the page, after 配当予想の変化.
    assert r.text.index(SECTION_HEADING) > r.text.index("配当予想の変化")


def test_summary_industry_chart_is_one_stacked_horizontal_bar(client, db):
    _seed_summary_scenario(db)

    section = _section(client.get("/summary").text)

    # One chart only (the count-basis chart is gone), drawn with
    # Chart.js as a stacked horizontal bar.
    assert section.count("<canvas") == 1
    assert "industry-count-chart" not in section
    assert "new Chart" in section
    script = _industry_script(section)
    assert re.search(r"type:\s*['\"]bar['\"]", script)
    assert re.search(r"indexAxis:\s*['\"]y['\"]", script)
    assert not re.search(r"type:\s*['\"]pie['\"]", script)
    # Stacked on both axes, so the segments pile into a single bar
    # per industry.
    assert re.search(r"stacked\s*:\s*true", script)


def test_summary_industry_chart_has_no_legend(client, db):
    # Industry names sit on the category axis and stocks are named
    # in the tooltips, so the chart must turn its legend off.
    _seed_summary_scenario(db)

    section = _section(client.get("/summary").text)

    script = _industry_script(section)
    assert re.search(r"legend\s*:\s*\{[^}]*display\s*:\s*false", script)


def test_summary_segments_have_white_borders(client, db):
    # Segment boundaries use the surface colour, read from the
    # --color-surface CSS variable (Issue #295, decision 14):
    # no hard-coded '#fff' literal.
    _seed_summary_scenario(db)

    section = _section(client.get("/summary").text)

    script = _industry_script(section)
    assert "borderColor: '#fff'" not in script
    assert 'borderColor: "#fff"' not in script
    assert "--color-surface" in script
    assert "getComputedStyle" in script
    assert re.search(r"borderWidth\s*:\s*[1-9]", script)


def test_summary_chart_area_is_wide_and_scrolls_horizontally(client, db):
    # About twice the old 640px width; what does not fit scrolls.
    _seed_summary_scenario(db)

    section = _section(client.get("/summary").text)

    widths = [
        int(w) for w in re.findall(r"(?:max-)?width\s*:\s*(\d+)px", section)
    ]
    assert any(w >= 1000 for w in widths)
    assert re.search(r"overflow-x\s*:\s*(auto|scroll)", section)


def test_summary_labels_carry_stock_count_and_percentage(client, db):
    # Scenario totals: value 430000 (情報・通信業 200000 over 2
    # stocks, 銀行業 150000, 未分類 80000, サービス業 0).
    _seed_summary_scenario(db)

    section = _section(client.get("/summary").text)

    # Labels are 「業種名 N銘柄 P%」 with P the share of the total
    # evaluation value, one decimal.
    assert "情報・通信業 2銘柄 46.5%" in section
    assert "銀行業 1銘柄 34.9%" in section
    assert "未分類 1銘柄 18.6%" in section
    assert "サービス業 1銘柄 0.0%" in section
    # The old label form (no stock count) is not used any more.
    assert "情報・通信業 46.5%" not in section
    # One label array, in industry value order (descending).
    assert ["情報・通信業", "銀行業", UNCLASSIFIED, "サービス業"] \
        in _label_sequences(section)
    assert len(_label_arrays(section)) == 1


def test_summary_chart_sorted_by_value_with_matching_segments(client, db):
    # One 銀行業 code worth 300000, and three 情報・通信業 codes
    # worth 10000 each (30000 in total): the single chart leads
    # with 銀行業, and the segments follow in the same order.
    _seed_holding(db, "1001", name="銀行銘柄", industry="銀行業",
                  price=3000, shares=100)
    for code in ("2001", "2002", "2003"):
        _seed_holding(db, code, name=f"銘柄{code}", industry="情報・通信業",
                      price=100, shares=100)

    section = _section(client.get("/summary").text)

    assert ["銀行業 1銘柄 90.9%", "情報・通信業 3銘柄 9.1%"] \
        in _label_arrays(section)
    segments = _segments(section)
    assert [s["industry"] for s in segments] == [
        "銀行業", "情報・通信業", "情報・通信業", "情報・通信業",
    ]
    assert float(segments[0]["value"]) == 300000.0
    assert [float(s["value"]) for s in segments[1:]] == [10000.0] * 3


def test_summary_embeds_stock_segments(client, db):
    _seed_summary_scenario(db)

    section = _section(client.get("/summary").text)

    segments = _segments(section)
    by_code = {s["code"]: s for s in segments}
    # Every held stock appears once, with its name, its industry
    # and its evaluation value, so the tooltip can name it.
    assert set(by_code) == {"1001", "1002", "2001", "3001", "4001"}
    assert by_code["1001"]["name"] == "銘柄1001"
    assert by_code["1001"]["industry"] == "情報・通信業"
    # Every segment carries its holding row's account type
    # (the scenario seeds every holding in 特定).
    for seg in segments:
        assert seg["account_type"] == "特定"
    assert float(by_code["1001"]["value"]) == 100000.0
    assert float(by_code["2001"]["value"]) == 150000.0
    # The price-less stock is embedded too, at value 0.
    assert float(by_code["4001"]["value"]) == 0.0
    # Segments inside an industry are ordered by value descending.
    grouped = _segments_by_industry(section)
    for segs in grouped.values():
        values = [float(s["value"]) for s in segs]
        assert values == sorted(values, reverse=True)
    # Every segment carries a hex shade color.
    for seg in segments:
        assert _HEX_COLOR.match(seg["color"])


def test_summary_embeds_segments_per_holding_row(client, db):
    # One code held in two accounts embeds as two segments (one
    # per holding row), each with its account_type and its own
    # value, adjacent and ordered by row value descending inside
    # the code (the code's total, 150000, puts it before 2001's
    # 100000). The axis label's count is the row count (3).
    _seed_holding(db, "1001", name="銘柄1001", industry="銀行業",
                  price=1000, shares=100, account_type="特定")
    db.execute(
        "INSERT INTO holdings(code, account_type, avg_price, shares)"
        " VALUES ('1001', 'NISA', 900, 50)"
    )
    db.commit()
    _seed_holding(db, "2001", name="銘柄2001", industry="銀行業",
                  price=500, shares=200, account_type="特定")

    section = _section(client.get("/summary").text)

    segments = _segments(section)
    assert [(s["code"], s["account_type"], float(s["value"]))
            for s in segments] == [
        ("1001", "特定", 100000.0),
        ("1001", "NISA", 50000.0),
        ("2001", "特定", 100000.0),
    ]
    assert "銀行業 3銘柄 100.0%" in section


def test_summary_segment_colors_derive_from_industry_base(client, db):
    # Three 情報・通信業 stocks of decreasing value and one 銀行業
    # stock: the largest segment of each industry takes the
    # industry's fixed base color, the rest are lighter shades of
    # that same base, all distinct.
    _seed_holding(db, "1001", name="銘柄1001", industry="情報・通信業",
                  price=3000, shares=100)
    _seed_holding(db, "1002", name="銘柄1002", industry="情報・通信業",
                  price=2000, shares=100)
    _seed_holding(db, "1003", name="銘柄1003", industry="情報・通信業",
                  price=1000, shares=100)
    _seed_holding(db, "2001", name="銘柄2001", industry="銀行業",
                  price=500, shares=100)

    section = _section(client.get("/summary").text)

    grouped = _segments_by_industry(section)
    it_colors = [s["color"] for s in grouped["情報・通信業"]]
    assert it_colors[0].lower() == _expected_color("情報・通信業")
    assert len({c.lower() for c in it_colors}) == 3
    lightness = [_lightness(c) for c in it_colors]
    assert lightness == sorted(lightness)
    assert len(set(lightness)) == 3
    bank_colors = [s["color"] for s in grouped["銀行業"]]
    assert bank_colors[0].lower() == _expected_color("銀行業")


def test_summary_no_count_basis_chart(client, db):
    _seed_summary_scenario(db)

    section = _section(client.get("/summary").text)

    # The count-basis chart is abolished: no heading, no canvas.
    assert "銘柄数ベース" not in section
    assert "industry-count-chart" not in section
    # Its old labels (share of the stock count) are gone too:
    # 情報・通信業 was 40.0% on the count basis.
    assert "情報・通信業 40.0%" not in section
    assert "情報・通信業 2銘柄 40.0%" not in section


def test_summary_value_heading_shows_total_value(client, db):
    # Scenario totals: value 430000 across the four industries
    # (200000 + 150000 + 80000 + 0), over five distinct held
    # codes (1001, 1002, 2001, 3001, 4001).
    _seed_summary_scenario(db)

    section = _section(client.get("/summary").text)

    # The heading is 「{総銘柄数}銘柄 評価額合計： ¥{合計評価額}」:
    # the total stock count first, then the total value in the
    # app's yen format, after a full-width colon plus one
    # half-width space.
    assert "5銘柄 評価額合計： ¥430,000" in section
    # The old heading form is gone.
    assert "評価額ベース" not in section
    assert "（合計" not in section


def test_summary_heading_stock_count_follows_the_data(client, db):
    # A different portfolio: two distinct codes, one of them
    # (1001) held in two accounts. The heading's stock count is
    # the number of holding rows (3), not the number of distinct
    # held codes (2) and not a constant from the scenario.
    # Values: 1001 is 1000 x (100 + 50) = 150000, 2001 is
    # 500 x 300 = 150000, so the total is 300000.
    _seed_holding(db, "1001", industry="銀行業", price=1000, shares=100,
                  account_type="特定")
    db.execute(
        "INSERT INTO holdings(code, account_type, avg_price, shares)"
        " VALUES ('1001', 'NISA', 900, 50)"
    )
    db.commit()
    _seed_holding(db, "2001", industry="情報・通信業", price=500, shares=300)

    section = _section(client.get("/summary").text)

    assert "3銘柄 評価額合計： ¥300,000" in section
    assert "2銘柄 評価額合計" not in section


def test_summary_heading_total_follows_the_data(client, db):
    # A different portfolio: value 330000 (300000 + 3 x 10000).
    _seed_holding(db, "1001", industry="銀行業", price=3000, shares=100)
    for code in ("2001", "2002", "2003"):
        _seed_holding(db, code, industry="情報・通信業", price=100,
                      shares=100)

    section = _section(client.get("/summary").text)

    # Four distinct codes (1001, 2001, 2002, 2003) and a total
    # value of 330000, in the new heading form.
    assert "4銘柄 評価額合計： ¥330,000" in section
    assert "評価額ベース" not in section


def test_summary_value_chart_notes_price_less_stocks(client, db):
    # The scenario has one price-less held code (4001, サービス業):
    # it is invisible on the chart, so the chart must say so,
    # with the count.
    _seed_summary_scenario(db)

    body = client.get("/summary").text

    section = _section(body)
    assert "価格未取得" in section
    assert "反映されていない" in section
    assert "1件" in section


def test_summary_value_chart_note_counts_distinct_codes(client, db):
    _seed_holding(db, "1001", industry="銀行業", price=1000, shares=100)
    # Two distinct price-less codes; 4001 is held in two accounts
    # but is still one stock for the note's count.
    _seed_holding(db, "4001", industry="サービス業", price=None, shares=100,
                  account_type="特定")
    db.execute(
        "INSERT INTO holdings(code, account_type, avg_price, shares)"
        " VALUES ('4001', 'NISA', 900, 50)"
    )
    _seed_holding(db, "4002", industry="情報・通信業", price=None, shares=100)
    db.commit()

    body = client.get("/summary").text

    section = _section(body)
    assert "価格未取得" in section
    assert "2件" in section


def test_summary_no_note_when_all_prices_fetched(client, db):
    _seed_holding(db, "1001", industry="情報・通信業", price=1000, shares=100)
    _seed_holding(db, "2001", industry="銀行業", price=500, shares=300)

    body = client.get("/summary").text

    section = _section(body)
    assert "価格未取得" not in section


def _tooltip_callback(script):
    """The body of the tooltip label callback in the chart script."""
    match = re.search(
        r"tooltip\s*:\s*\{.*?callbacks\s*:\s*\{.*?label\s*:\s*"
        r"function\s*\([^)]*\)\s*\{(?P<body>.*?)\n\s*\}\s*\n",
        script, re.DOTALL)
    assert match, "tooltip label callback not found"
    return match.group("body")


def test_summary_tooltip_names_the_stock(client, db):
    # The tooltip must show the stock (name and code), its
    # evaluation value and its share of the total evaluation
    # value. This pins the callback's behaviour, not just the
    # presence of the word "tooltip": dropping the value or the
    # percentage from the callback, or computing the percentage
    # against anything other than the total of all segments,
    # must fail here.
    # Scenario totals: value 430000 in total; 1001 is 100000
    # (23.3%), 2001 is 150000 (34.9%), 4001 is 0 (0.0%).
    _seed_summary_scenario(db)

    section = _section(client.get("/summary").text)

    script = _industry_script(section)
    assert "tooltip" in script.lower()
    # The percentage denominator is the total evaluation value:
    # the sum of every embedded segment's value (the same total
    # the heading and the axis labels use), computed once.
    assert re.search(
        r"industryTotal\s*=\s*INDUSTRY_SEGMENTS\.reduce\("
        r"function\s*\(\s*sum\s*,\s*segment\s*\)\s*\{"
        r"\s*return\s+sum\s*\+\s*segment\.value\s*;\s*\}\s*,\s*0\s*\)",
        script)
    callback = _tooltip_callback(script)
    # The callback reads the hovered segment itself.
    assert "ctx.dataset.segment" in callback
    # The share is the segment's value over the total, as a
    # percentage with one decimal (with 0.0% when there is no
    # total, e.g. every price is missing).
    assert re.search(
        r"pct\s*=\s*industryTotal\s*\?\s*\(\s*segment\.value"
        r"\s*/\s*industryTotal\s*\*\s*100\s*\)\.toFixed\(1\)"
        r"\s*:\s*'0\.0'", callback)
    # The returned label is exactly
    # "name (code)： account_type： ¥value (pct%)": half-width
    # parentheses around the code, a full-width colon plus one
    # half-width space as each separator, the segment's account
    # type, the value formatted with locale digit grouping, and
    # the percentage followed by %.
    assert re.search(
        r"return\s+segment\.name\s*\+\s*' \('\s*\+\s*"
        r"segment\.code\s*\+\s*'\)： '\s*\+\s*"
        r"segment\.account_type\s*\+\s*'： ¥'\s*\+\s*"
        r"segment\.value\.toLocaleString\(\s*'ja-JP'\s*\)"
        r"\s*\+\s*' \('\s*\+\s*pct\s*\+\s*'%\)'\s*;",
        callback)
    # The data the tooltip names is embedded, with the values
    # the expected percentages above are computed from.
    segments = _segments(section)
    assert segments
    by_code = {s["code"]: s for s in segments}
    total = sum(float(s["value"]) for s in segments)
    assert total == 430000.0
    expected_pct = {
        code: f"{float(seg['value']) / total * 100:.1f}"
        for code, seg in by_code.items()
    }
    assert expected_pct["1001"] == "23.3"
    assert expected_pct["2001"] == "34.9"
    assert expected_pct["4001"] == "0.0"


def _tooltip_title_callback(script):
    """The body of the tooltip title callback in the chart script."""
    match = re.search(
        r"title\s*:\s*(?:function\s*\([^)]*\)|\([^)]*\)\s*=>)\s*"
        r"\{(?P<body>.*?)\n\s*\},?\s*\n",
        script, re.DOTALL)
    assert match, "tooltip title callback not found"
    return match.group("body")


# Numeric fields, other than a segment's own "value", that may carry
# a per-industry total on an embedded row or segment object.
_TOTAL_FIELDS = (
    "total", "total_value", "industry_total", "industry_value",
    "industry_total_value", "amount",
)


def _embedded_industry_totals(section):
    """Per-industry totals embedded in the page as server-side data.

    Accepts the shapes a server-side embedding can take: a list of
    row objects carrying an industry and a total field, a mapping
    of industry name to total, a parallel list of totals in label
    (bar) order, or a total field carried on each segment object.
    Segment objects themselves (code/name/value/color) do not
    count: their "value" is the stock's value, not the industry's.
    Returns a dict of industry -> float total (possibly empty).
    """
    totals = {}
    label_arrays = _label_arrays(section)
    labels = label_arrays[0] if label_arrays else []
    label_industries = [_LABEL_SUFFIX.sub("", v) for v in labels]

    def note(industry, value):
        if isinstance(value, (int, float)) and not isinstance(value, bool):
            totals.setdefault(industry, float(value))

    def walk(value):
        if isinstance(value, dict):
            if "industry" in value and isinstance(value.get("industry"), str):
                for field in _TOTAL_FIELDS:
                    if field in value:
                        note(value["industry"], value[field])
                if {"code", "name", "value", "color"} <= set(value):
                    # A segment: an extra total field is the
                    # server-side industry total for its industry.
                    for field in _TOTAL_FIELDS:
                        if field in value:
                            note(value["industry"], value[field])
                elif "value" in value and "code" not in value:
                    note(value["industry"], value["value"])
            elif value and all(
                    isinstance(v, (int, float)) and not isinstance(v, bool)
                    for v in value.values()):
                # A mapping of industry name -> total.
                for industry, total in value.items():
                    if industry in label_industries:
                        note(industry, total)
            for v in value.values():
                walk(v)
        elif isinstance(value, list):
            if (value and len(value) == len(label_industries)
                    and all(isinstance(v, (int, float))
                            and not isinstance(v, bool) for v in value)):
                # A parallel list of totals in label (bar) order.
                for industry, total in zip(label_industries, value):
                    note(industry, total)
            for v in value:
                walk(v)

    for value in _json_values(section):
        walk(value)
    return totals


def test_summary_embeds_industry_totals_from_server(client, db):
    # The industry totals the tooltip title shows come from the
    # server: the per-industry "value" of industry_breakdown,
    # embedded in the page. Scenario totals: 情報・通信業 200000
    # (1000x100 + 2000x50), 銀行業 150000 (500x300), 未分類 80000
    # (800x100), サービス業 0 (price not fetched).
    _seed_summary_scenario(db)

    section = _section(client.get("/summary").text)

    expected = {
        r["industry"]: float(r["value"])
        for r in services.industry_breakdown(db)
    }
    assert expected == {
        "情報・通信業": 200000.0,
        "銀行業": 150000.0,
        UNCLASSIFIED: 80000.0,
        "サービス業": 0.0,
    }
    assert _embedded_industry_totals(section) == expected


def test_summary_embeds_industry_totals_follow_the_data(client, db):
    # A different portfolio embeds different totals, so the totals
    # cannot be constants: 銀行業 300000 (3000x100) and
    # 情報・通信業 30000 (3 codes x 100x100).
    _seed_holding(db, "1001", industry="銀行業", price=3000, shares=100)
    for code in ("2001", "2002", "2003"):
        _seed_holding(db, code, industry="情報・通信業", price=100,
                      shares=100)

    section = _section(client.get("/summary").text)

    assert _embedded_industry_totals(section) == {
        "銀行業": 300000.0,
        "情報・通信業": 30000.0,
    }


def _returned_expression(callback):
    """The return expression of a callback, with the variables it
    uses expanded by their assignments in the same callback (one
    level), so a value formatted into a variable just above the
    return is checked together with the return itself."""
    match = re.search(r"return\s+(?P<expr>[^;]+);", callback)
    assert match, callback
    expr = match.group("expr")
    expanded = expr
    for var in set(re.findall(r"\b([A-Za-z_$][\w$]*)\b", expr)):
        assign = re.search(
            r"(?:const|let|var)\s+" + re.escape(var) + r"\s*=\s*([^;]+);",
            callback)
        if assign:
            expanded = re.sub(
                r"\b" + re.escape(var) + r"\b",
                "(" + assign.group(1) + ")", expanded)
    return expanded


def test_summary_tooltip_title_shows_industry_total(client, db):
    # The tooltip's first line shows the industry, its stock
    # count, its total evaluation value and its share, in the
    # amount-then-percentage order of the tooltip body:
    # 「業種名 N銘柄 ¥x,xxx,xxx (P%)」. With the scenario, the
    # titles are e.g. 「情報・通信業 2銘柄 ¥200,000 (46.5%)」
    # and 「銀行業 1銘柄 ¥150,000 (34.9%)」: the industry name
    # and stock count, then the yen sign and the industry total
    # formatted with locale digit grouping (no fraction), then
    # the percentage in half-width parentheses.
    _seed_summary_scenario(db)

    section = _section(client.get("/summary").text)

    # The labels the titles build on, and the totals they show,
    # are the embedded server-side ones.
    assert "情報・通信業 2銘柄 46.5%" in section
    assert "銀行業 1銘柄 34.9%" in section
    assert _embedded_industry_totals(section)["情報・通信業"] == 200000.0
    assert _embedded_industry_totals(section)["銀行業"] == 150000.0

    script = _industry_script(section)
    callback = _tooltip_title_callback(script)
    assert "¥" in callback
    # The amount is formatted with locale digit grouping.
    assert re.search(
        r"\.toLocaleString\(\s*['\"]ja-JP['\"]\s*\)", callback), callback
    # The title is returned by the callback, and in the returned
    # expression the yen amount comes before the parenthesised
    # percentage: 「… ¥合計 (P%)」, in that order.
    returned = _returned_expression(callback)
    assert "¥" in returned, returned
    yen_at = returned.index("¥")
    paren_at = returned.find("(", yen_at)
    assert paren_at != -1, returned
    assert "%" in returned[paren_at:], returned
    # The raw axis label (「業種名 N銘柄 P%」, percentage last)
    # must not be used as the title's prefix as-is: the label
    # has to be transformed so its percentage moves after the
    # amount (e.g. by matching / slicing / replacing it), or
    # the title built from data other than the raw label.
    # Appending the amount to the untouched label would keep
    # the old percentage-then-amount order.
    assert not re.search(
        r"return\s+[^;]*\.label\s*\+", callback), callback
    assert not re.search(
        r"return\s+label\s*\+", callback), callback
    if ".label" in callback or re.search(r"\blabel\b", callback):
        assert any(op in callback for op in (
            ".replace(", ".slice(", ".split(", ".match(",
            ".substring(", ".substr(", "indexOf(",
        )), callback


def test_summary_tooltip_title_orders_amount_before_percentage(client, db):
    # Dedicated pin for the order itself: in the title
    # callback's returned expression, the yen-formatted amount
    # precedes the parenthesised percentage, and no percentage
    # part precedes the amount in that expression. The old form
    # 「業種名 N銘柄 P% ¥合計」 (percentage, then amount, no
    # parentheses) must fail here.
    _seed_summary_scenario(db)

    section = _section(client.get("/summary").text)

    script = _industry_script(section)
    callback = _tooltip_title_callback(script)
    returned = _returned_expression(callback)
    assert "¥" in returned, returned
    yen_at = returned.index("¥")
    # No '%' literal and no percentage variable is concatenated
    # before the yen amount in the returned expression.
    assert "%" not in returned[:yen_at], returned
    # After the amount: an opening parenthesis, then the
    # percentage (a pct variable or a '%' literal), then '%'.
    after = returned[yen_at:]
    assert "(" in after, returned
    assert "%" in after, returned
    assert after.index("(") < after.rindex("%"), returned


def test_summary_tooltip_title_does_not_sum_segments(client, db):
    # The industry total has one source only: the embedded
    # server-side totals. The title callback must read the total
    # from that embedded data; it must not rebuild it by adding
    # up the industry's segments in JavaScript (no reduce, no
    # filtering INDUSTRY_SEGMENTS, no summing segment values).
    _seed_summary_scenario(db)

    section = _section(client.get("/summary").text)

    script = _industry_script(section)
    callback = _tooltip_title_callback(script)
    assert "reduce" not in callback
    assert "INDUSTRY_SEGMENTS" not in callback
    assert ".filter(" not in callback
    assert "segment.value" not in callback
    # Whatever total variable the callback reads, its definition
    # in the script must be the embedded server-side data, not a
    # computation over the segments.
    total_vars = set(re.findall(
        r"\b([A-Za-z_$][\w$]*(?:[Tt]otal|[Tt]otals)[\w$]*)\b", callback))
    for var in total_vars:
        definition = re.search(
            r"(?:const|let|var)\s+" + re.escape(var) + r"\s*=\s*([^;]+);",
            script)
        if definition is not None:
            assert "INDUSTRY_SEGMENTS" not in definition.group(1)
            assert "reduce" not in definition.group(1)


def test_summary_axis_labels_have_no_yen_amount(client, db):
    # Only the tooltip title gains the yen amount: the axis labels
    # stay exactly 「業種名 N銘柄 P%」. (The plain substring checks
    # elsewhere cannot catch a label that grew a " ¥…" suffix, so
    # the embedded label arrays are checked exactly here.)
    _seed_summary_scenario(db)

    section = _section(client.get("/summary").text)

    label_arrays = _label_arrays(section)
    assert label_arrays
    for labels in label_arrays:
        for label in labels:
            assert "¥" not in label
            assert re.fullmatch(r".+ \d+銘柄 \d+\.\d+%", label)


def test_summary_charts_only_show_held_industries(client, db):
    _seed_holding(db, "1001", name="銀行銘柄", industry="銀行業",
                  price=1000, shares=100)
    # Not held: a purchase candidate and a stock with no holding.
    db.execute(
        "INSERT INTO stocks(code, name, market, industry)"
        " VALUES ('2001', '候補銘柄', '東証', '情報・通信業')"
    )
    db.execute("INSERT INTO candidates(code) VALUES ('2001')")
    _seed_price(db, "2001", 3000)
    db.execute(
        "INSERT INTO stocks(code, name, market, industry)"
        " VALUES ('2002', '未保有銘柄', '東証', '建設業')"
    )
    db.commit()

    section = _section(client.get("/summary").text)

    # Only the held industry appears, as the whole portfolio.
    assert "情報・通信業" not in section
    assert "建設業" not in section
    assert "銀行業 1銘柄 100.0%" in section
    for seq in _label_sequences(section):
        assert seq == ["銀行業"]
    segments = _segments(section)
    assert [s["industry"] for s in segments] == ["銀行業"]
    assert segments[0]["color"].lower() == _expected_color("銀行業")


def test_summary_normalized_industries_merge_into_one_bar(client, db):
    # The alias 「情報・通信」 normalizes to 「情報・通信業」, so the
    # two codes form one industry bar with two segments.
    _seed_holding(db, "1001", name="銘柄1001", industry="情報・通信業",
                  price=1000, shares=100)
    _seed_holding(db, "1002", name="銘柄1002", industry="情報・通信",
                  price=2000, shares=50)

    section = _section(client.get("/summary").text)

    assert "情報・通信業 2銘柄 100.0%" in section
    for seq in _label_sequences(section):
        assert seq == ["情報・通信業"]
    segments = _segments(section)
    assert {s["code"] for s in segments} == {"1001", "1002"}
    assert all(s["industry"] == "情報・通信業" for s in segments)
    assert segments[0]["color"].lower() == _expected_color("情報・通信業")


def test_summary_reit_industry_label_and_base_color(client, db):
    # A holding fetched as 「REIT銘柄一覧」 shows up as 「REIT」,
    # in the fixed slot right after the TSE 33 (position 33).
    _seed_holding(db, "1001", name="銘柄1001", industry="銀行業",
                  price=1000, shares=100)
    _seed_holding(db, "2001", name="銘柄2001", industry="REIT銘柄一覧",
                  price=2000, shares=100)

    section = _section(client.get("/summary").text)

    # Value order: REIT (200000) then 銀行業 (100000).
    assert [REIT, "銀行業"] in _label_sequences(section)
    grouped = _segments_by_industry(section)
    assert grouped[REIT][0]["color"].lower() == "#7ba7cc"
    assert grouped["銀行業"][0]["color"].lower() == "#b0562f"


def test_summary_tiny_industry_not_grouped_into_other(client, db):
    # 食料品 is 1000 of 201000 (0.5%): small, but it keeps its own
    # bar and axis label instead of being folded into 「その他」.
    _seed_holding(db, "1001", industry="銀行業", price=1000, shares=100)
    _seed_holding(db, "1002", industry="情報・通信業", price=1000, shares=100)
    _seed_holding(db, "1003", industry="食料品", price=10, shares=100)

    section = _section(client.get("/summary").text)

    assert "食料品 1銘柄 0.5%" in section
    for seq in _label_sequences(section):
        assert set(seq) == {"銀行業", "情報・通信業", "食料品"}
        assert "その他" not in seq


def _axis_block(script, axis):
    """The scales block for one axis ("x" or "y") in the chart script."""
    scales_match = re.search(r"scales\s*:\s*\{", script)
    assert scales_match, "scales not found"
    scales = script[scales_match.start():]
    match = re.search(r"\b" + axis + r"\s*:\s*\{", scales)
    assert match, axis + " scale not found"
    rest = scales[match.start():]
    if axis == "y":
        x_match = re.search(r"\bx\s*:\s*\{", rest)
        if x_match:
            rest = rest[:x_match.start()]
    return rest


def _ticks_callback_text(axis_block):
    """The text from a ticks callback in an axis block, or ""."""
    match = re.search(r"callback\s*:", axis_block)
    if not match:
        return ""
    return axis_block[match.start():match.start() + 500]


def _yen_formatted(text, value_expr):
    """True if text formats value_expr as yen: a string literal
    ending in the yen sign (so the sign sits immediately before
    the amount, with no intervening space) concatenated with the
    locale-grouped value. Accepts the formatting inline or via a
    variable assigned from that concatenation in the same text."""
    grouped = re.escape(value_expr) + r"\.toLocaleString\(\s*['\"]ja-JP['\"]\s*\)"
    direct = re.search(
        r"['\"][^'\"]*¥['\"]\s*\+\s*(?:\(\s*)?" + grouped, text)
    if direct:
        return True
    fallback = re.search(
        r"['\"][^'\"]*¥['\"]\s*\+[^;]*\.toLocaleString\("
        r"\s*['\"]ja-JP['\"]\s*\)", text)
    return bool(fallback) and value_expr in text


def test_summary_tooltip_body_shows_yen_amount(client, db):
    # The tooltip body (its second line) shows the segment's
    # evaluation value in yen form: 「銘柄名 (コード)： 口座区分：
    # ¥評価額 (全体比%)」 -- the yen sign immediately
    # before the locale-grouped value, after the name, code and
    # account type parts and before the percentage.
    _seed_summary_scenario(db)

    section = _section(client.get("/summary").text)

    script = _industry_script(section)
    callback = _tooltip_callback(script)
    # The yen sign is present in the label callback at all, and
    # it formats the segment's own value (not a total, not a
    # constant): the data behind it is the embedded segments.
    assert "¥" in callback, callback
    assert _yen_formatted(callback, "segment.value"), callback
    # The yen amount sits in the returned label after the
    # 「名前 (コード)： 口座区分： 」 prefix and before the
    # 「 (全体比%)」 suffix: in the return expression (or in
    # a variable it uses, assigned above it) the yen-formatted
    # value comes after the code part and before the percentage.
    assert "segment.name" in callback
    assert "segment.code" in callback
    assert "segment.account_type" in callback
    assert "pct" in callback
    yen_at = callback.index("¥")
    assert callback.index("segment.code") < callback.index(
        "segment.account_type")
    assert callback.index("segment.account_type") < yen_at
    assert yen_at < callback.rindex("pct")
    segments = _segments(section)
    assert {s["code"] for s in segments} >= {"1001", "2001"}
    by_code = {s["code"]: s for s in segments}
    assert float(by_code["1001"]["value"]) == 100000.0
    assert float(by_code["2001"]["value"]) == 150000.0


def test_summary_x_axis_ticks_show_yen_amount(client, db):
    # The numeric ticks under the chart (the x / value scale)
    # show amounts in yen form 「¥x,xxx,xxx」: the x scale's
    # ticks carry a callback that returns the yen sign
    # immediately before the tick value formatted with locale
    # digit grouping. Before this change the ticks had only a
    # color, so the axis showed plain numbers.
    _seed_summary_scenario(db)

    section = _section(client.get("/summary").text)

    script = _industry_script(section)
    x_block = _axis_block(script, "x")
    assert "ticks" in x_block
    callback_text = _ticks_callback_text(x_block)
    assert callback_text, x_block
    # The callback takes the tick value as its parameter and
    # formats that parameter (not a constant) as yen.
    param_match = re.search(
        r"callback\s*:\s*(?:function\s*\(\s*([A-Za-z_$][\w$]*)"
        r"|\(\s*([A-Za-z_$][\w$]*)\s*\)\s*=>"
        r"|([A-Za-z_$][\w$]*)\s*=>)",
        callback_text)
    assert param_match, callback_text
    param = next(g for g in param_match.groups() if g)
    assert _yen_formatted(callback_text, param), callback_text
    # The formatted value is what the callback produces: it is
    # returned, directly or via an arrow expression.
    assert "return" in callback_text or "=>" in callback_text


def test_summary_y_axis_ticks_have_no_yen_amount(client, db):
    # Invariant: only the x (value) ticks gain the yen form.
    # The y axis keeps carrying the industry labels
    # 「業種名 N銘柄 P%」 through the chart labels, and
    # its ticks must not gain a yen callback or a yen sign.
    _seed_summary_scenario(db)

    section = _section(client.get("/summary").text)

    script = _industry_script(section)
    y_block = _axis_block(script, "y")
    assert "ticks" in y_block
    assert "¥" not in y_block, y_block
    assert "callback" not in y_block, y_block
