"""Industry breakdown charts on /summary （業種別比率グラフ）.

Agreed spec (Issue #73, chart form revised 2026-11-29): the summary
page shows two horizontal bar charts of the current holdings broken
down by industry (stocks.industry), because a single basis hides part
of the picture:

1. by evaluation value — per industry, the sum over held codes of
   latest price x shares held;
2. by number of stocks — per industry, the count of distinct held
   codes.

Rules under test:
- Only currently held codes count (purchase candidates and codes no
  longer held do not).
- A held code whose industry has not been fetched yet (NULL) is
  grouped under 「未分類」.
- A held code with no fetched price contributes 0 to the value basis
  and still counts as one stock on the count basis.
- Because a price-less code is effectively invisible on the value
  chart, the value chart carries a note when at least one held code
  has no price: it says that some stocks are not reflected in the
  chart because their price has not been fetched, with the number of
  such stocks (distinct codes). With no price-less code, no note is
  shown. The count chart needs no note (the codes are counted
  correctly there).
- The same code held in two accounts is one stock on the count basis,
  while its value sums both accounts' shares.
- The charts sit at the end of the summary page, after 配当予想の変化,
  and are drawn with Chart.js as horizontal bars (one bar per held
  industry).
- Each chart is sorted by its own basis value, descending: the value
  chart by evaluation value, the count chart by number of stocks.
  The two charts can therefore list the industries in different
  orders.
- There is no legend: the industry names sit on the category axis.
  The axis labels carry the industry's share as a percentage with
  one decimal (e.g. 「情報・通信業 12.3%」): on the value basis the
  share of the total evaluation value, on the count basis the share
  of the total number of stocks. The tooltips show the raw value
  and the share too.
- Each chart's heading also carries the basis total, so the
  denominator behind the percentages is visible: the value chart's
  heading shows the total evaluation value (comma-separated), and
  the count chart's heading shows the total number of stocks.
- Small industries are not grouped into 「その他」: every held
  industry gets its own bar.

Additional rules (agreed 2026-11-29, recorded on Issue #73):
- Before aggregation and coloring, industry names are normalized to
  the official TSE names through an explicit alias table. Known
  aliases: 「情報・通信」 -> 「情報・通信業」, 「証券業」 ->
  「証券、商品先物取引業」. Codes that normalize to the same official
  name merge into one industry. Values with no alias entry are used
  as-is.
- The fetched value 「REIT銘柄一覧」 is not an exchange industry at
  all (it sticks to REIT investment corporations, which have no TSE
  industry); it is replaced by the app's own category name 「REIT」
  and treated as an industry of its own — never folded into
  「未分類」.
- Bar colors are fixed per industry, not assigned by rank or by
  position on the chart: the color is decided by the industry's
  position in a canonical order. The canonical order is: the TSE 33
  industries in their official order, then 「REIT」, then any other
  industry values outside the list sorted by name, and 「未分類」
  last of all. The DESIGN.md section 7 palette (10 colors) cycles
  by position (position mod 10). Positions of the TSE industries
  and of 「REIT」 are fixed by the canonical order itself, so an
  industry keeps its color no matter which other industries are
  held or how the bars are sorted, and industries that are not
  held never appear on the charts.

The aggregation lives in services.industry_breakdown(conn), returning
one row per industry as a dict with keys "industry", "value" and
"count". The price store is deliberately not pinned down: the seeds
put the same price into price_points (latest row) and
daily_snapshots (latest close), so the tests verify the arithmetic of
"latest price x shares" whichever store the implementation reads.
"""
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
    """The fixed color of an industry under the canonical mapping.

    ``unlisted`` names the industry values outside the TSE list (and
    not REIT) that are present alongside; they sit after the fixed
    REIT slot, sorted by name, and 「未分類」 sits after them.
    """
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
    _seed_holding(db, "1001", industry="情報・通信業", price=1000, shares=100)
    _seed_holding(db, "1002", industry="情報・通信業", price=2000, shares=50)
    _seed_holding(db, "2001", industry="銀行業", price=500, shares=300)
    _seed_holding(db, "3001", industry=None, price=800, shares=100)
    _seed_holding(db, "4001", industry="サービス業", price=None, shares=100)


def _section(body):
    assert SECTION_HEADING in body
    return body[body.index(SECTION_HEADING):]


_HEX_COLOR = re.compile(r"^#[0-9a-fA-F]{6}$")
_PERCENT_SUFFIX = re.compile(r"\s+\d+\.\d+%$")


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
    """The charts' label arrays, exactly as embedded (with shares)."""
    return [
        a for a in _json_arrays(section)
        if all(isinstance(v, str) for v in a)
        and not all(_HEX_COLOR.match(v) for v in a)
    ]


def _label_sequences(section):
    """Per-chart industry name sequences, shares stripped off."""
    return [
        [_PERCENT_SUFFIX.sub("", v) for v in a]
        for a in _label_arrays(section)
    ]


def _color_sequences(section):
    """Per-chart bar color arrays, in each chart's bar order."""
    return [
        a for a in _json_arrays(section)
        if all(isinstance(v, str) and _HEX_COLOR.match(v) for v in a)
    ]


def _number_arrays(section):
    return [
        a for a in _json_arrays(section)
        if all(
            isinstance(v, (int, float)) and not isinstance(v, bool)
            for v in a
        )
    ]


def _industry_script(section):
    """The script block that builds the industry charts."""
    chart_at = section.index("new Chart")
    script = section[section.rfind("<script", 0, chart_at):]
    return script[:script.index("</script>")]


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


def test_breakdown_same_code_two_accounts_counts_once(db):
    _seed_holding(db, "1001", industry="銀行業", price=1000, shares=100,
                  account_type="特定")
    db.execute(
        "INSERT INTO holdings(code, account_type, avg_price, shares)"
        " VALUES ('1001', 'NISA', 900, 50)"
    )
    db.commit()

    got = _as_map(services.industry_breakdown(db))

    # Value sums both accounts (100 + 50 shares); the stock counts once.
    assert got == {"銀行業": (150000.0, 1)}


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


# --- Summary page -----------------------------------------------------


def test_summary_has_industry_section_at_the_end(client, db):
    _seed_summary_scenario(db)

    r = client.get("/summary")

    assert r.status_code == 200
    assert SECTION_HEADING in r.text
    # The section is the last one on the page, after 配当予想の変化.
    assert r.text.index(SECTION_HEADING) > r.text.index("配当予想の変化")


def test_summary_industry_charts_are_horizontal_bars(client, db):
    _seed_summary_scenario(db)

    section = _section(client.get("/summary").text)

    # Two charts (value basis and count basis), drawn with Chart.js.
    assert section.count("<canvas") >= 2
    assert "new Chart" in section
    script = _industry_script(section)
    # Horizontal bars: Chart.js bar type with a vertical index axis,
    # and no pie chart left in the industry script.
    assert re.search(r"type:\s*['\"]bar['\"]", script)
    assert re.search(r"indexAxis:\s*['\"]y['\"]", script)
    assert not re.search(r"type:\s*['\"]pie['\"]", script)


def test_summary_industry_charts_have_no_legend(client, db):
    # Industry names sit on the category axis, so the charts must
    # turn their legend off instead of repeating the names there.
    _seed_summary_scenario(db)

    section = _section(client.get("/summary").text)

    script = _industry_script(section)
    assert re.search(r"legend\s*:\s*\{[^}]*display\s*:\s*false", script)


def test_summary_charts_sorted_by_their_own_basis(client, db):
    # One 銀行業 code worth 300000, and three 情報・通信業 codes
    # worth 10000 each (30000 in total): the value chart leads with
    # 銀行業, the count chart leads with 情報・通信業. Each chart
    # is sorted by its own basis, descending, and each bar keeps
    # its industry's fixed color in that chart's order.
    _seed_holding(db, "1001", industry="銀行業", price=3000, shares=100)
    for code in ("2001", "2002", "2003"):
        _seed_holding(db, code, industry="情報・通信業", price=100,
                      shares=100)

    section = _section(client.get("/summary").text)

    # Data arrays in each chart's bar order.
    assert [300000, 30000] in _number_arrays(section)
    assert [3, 1] in _number_arrays(section)
    # Label arrays carry each basis' shares, in the same order:
    # value 300000/330000 = 90.9% and 30000/330000 = 9.1%;
    # count 3/4 = 75.0% and 1/4 = 25.0%.
    assert ["銀行業 90.9%", "情報・通信業 9.1%"] in _label_arrays(section)
    assert ["情報・通信業 75.0%", "銀行業 25.0%"] in _label_arrays(section)
    # Colors follow the bars of each chart: 銀行業 is canonical
    # position 27 (#b0562f), 情報・通信業 position 24 (#2e8b8b).
    assert ["#b0562f", "#2e8b8b"] in _color_sequences(section)
    assert ["#2e8b8b", "#b0562f"] in _color_sequences(section)


def test_summary_industry_charts_carry_both_bases_data(client, db):
    _seed_summary_scenario(db)

    body = client.get("/summary").text

    section = _section(body)
    # Both bases are labelled, and every group label is in the data.
    assert "評価額" in section
    assert "銘柄数" in section
    for label in ("情報・通信業", "銀行業", "サービス業", UNCLASSIFIED):
        assert label in section
    # Value-basis totals (latest price x shares, summed per industry).
    assert "200000" in section  # 情報・通信業: 1000x100 + 2000x50
    assert "150000" in section  # 銀行業: 500x300
    assert "80000" in section   # 未分類: 800x100
    # The value data is embedded largest first.
    assert [200000, 150000, 80000, 0] in _number_arrays(section)


def test_summary_value_chart_notes_price_less_stocks(client, db):
    # The scenario has one price-less held code (4001, サービス業):
    # it is invisible on the value chart, so the chart must say so,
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


# --- Fixed industry colors --------------------------------------------


def test_summary_industry_colors_follow_canonical_positions(client, db):
    # 建設業 has the largest value, so on the value chart it leads;
    # the bar colors still come from the canonical positions 0, 1
    # and 2, not from the bar order.
    _seed_holding(db, "1001", industry="水産・農林業", price=2000, shares=100)
    _seed_holding(db, "1002", industry="鉱業", price=1000, shares=100)
    _seed_holding(db, "1003", industry="建設業", price=3000, shares=100)

    section = _section(client.get("/summary").text)

    # Value chart order: 建設業 (300000), 水産・農林業 (200000),
    # 鉱業 (100000); colors stay with their industries.
    assert ["建設業", "水産・農林業", "鉱業"] in _label_sequences(section)
    assert ["#4a7fb5", "#20304d", "#38557f"] in _color_sequences(section)


def test_summary_industry_color_wraps_after_ten(client, db):
    # ガラス・土石製品 is the 11th industry (position 10), so the
    # palette cycles back to the first color: both bars take the
    # color of position 0 on either chart.
    _seed_holding(db, "1001", industry="水産・農林業", price=2000, shares=100)
    _seed_holding(db, "1002", industry="ガラス・土石製品", price=1000,
                  shares=100)

    section = _section(client.get("/summary").text)

    sequences = _color_sequences(section)
    assert sequences
    assert all(seq == ["#20304d", "#20304d"] for seq in sequences)


def test_summary_industry_colors_stable_with_few_holdings(client, db):
    _seed_holding(db, "1001", industry="情報・通信業", price=2000, shares=100)
    _seed_holding(db, "2001", industry="銀行業", price=1500, shares=100)

    section = _section(client.get("/summary").text)

    # Value chart order is 情報・通信業 then 銀行業, and each bar
    # carries its canonical color (positions 24 and 27).
    assert ["#2e8b8b", "#b0562f"] in _color_sequences(section)


def test_summary_industry_colors_stable_with_many_holdings(client, db):
    # The same two industries as the few-holdings case, plus three
    # more: adding holdings must not move their colors.
    _seed_holding(db, "1001", industry="情報・通信業", price=2000, shares=100)
    _seed_holding(db, "2001", industry="銀行業", price=1500, shares=100)
    _seed_holding(db, "3001", industry="建設業", price=3000, shares=100)
    _seed_holding(db, "3002", industry="食料品", price=500, shares=100)
    _seed_holding(db, "3003", industry="サービス業", price=800, shares=100)

    section = _section(client.get("/summary").text)

    # Value chart order (all values distinct): 建設業 300000,
    # 情報・通信業 200000, 銀行業 150000, サービス業 80000,
    # 食料品 50000 — with the canonical color of each industry.
    assert ["建設業", "情報・通信業", "銀行業", "サービス業", "食料品"] \
        in _label_sequences(section)
    assert ["#4a7fb5", "#2e8b8b", "#b0562f", "#4a7fb5", "#7ba7cc"] \
        in _color_sequences(section)


def test_summary_unlisted_industries_appended_after_canonical(client, db):
    # Industry values outside the TSE list sit after the 33 and the
    # REIT slot, sorted by name, and 未分類 comes after them; the
    # value chart's bar order does not change their colors.
    _seed_holding(db, "1001", industry="銀行業", price=1000, shares=100)
    _seed_holding(db, "2001", industry="テストA業", price=2000, shares=100)
    _seed_holding(db, "2002", industry="テストB業", price=1500, shares=100)
    _seed_holding(db, "3001", industry=None, price=800, shares=100)

    section = _section(client.get("/summary").text)

    # Value chart order: テストA業 (200000), テストB業 (150000),
    # 銀行業 (100000), 未分類 (80000). Colors by canonical
    # position: テストA業 34, テストB業 35, 銀行業 27, 未分類 36.
    assert ["テストA業", "テストB業", "銀行業", UNCLASSIFIED] \
        in _label_sequences(section)
    assert ["#2e8b8b", "#66a03c", "#b0562f", "#d99a2b"] \
        in _color_sequences(section)


def test_summary_charts_only_show_held_industries(client, db):
    _seed_holding(db, "1001", industry="銀行業", price=1000, shares=100)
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

    # Only the held industry appears, with its fixed color even
    # though it is the only bar on each chart.
    assert "情報・通信業" not in section
    assert "建設業" not in section
    assert "銀行業 100.0%" in section
    for seq in _label_sequences(section):
        assert seq == ["銀行業"]
    for seq in _color_sequences(section):
        assert seq == ["#b0562f"]


def test_summary_normalized_industries_merge_into_one_bar(client, db):
    # The alias 「情報・通信」 normalizes to 「情報・通信業」, so the
    # two codes form one industry with the official name's color.
    _seed_holding(db, "1001", industry="情報・通信業", price=1000, shares=100)
    _seed_holding(db, "1002", industry="情報・通信", price=2000, shares=50)

    section = _section(client.get("/summary").text)

    # The merged industry is the whole portfolio on both bases.
    assert "情報・通信業 100.0%" in section
    for seq in _label_sequences(section):
        assert seq == ["情報・通信業"]
    for seq in _color_sequences(section):
        assert seq == [_expected_color("情報・通信業")]


def test_summary_reit_industry_color_and_label(client, db):
    # A holding fetched as 「REIT銘柄一覧」 shows up as 「REIT」,
    # in the fixed slot right after the TSE 33 (position 33).
    _seed_holding(db, "1001", industry="銀行業", price=1000, shares=100)
    _seed_holding(db, "2001", industry="REIT銘柄一覧", price=2000, shares=100)

    section = _section(client.get("/summary").text)

    # Value chart order: REIT (200000) then 銀行業 (100000), each
    # with its canonical color (positions 33 and 27).
    assert [REIT, "銀行業"] in _label_sequences(section)
    assert ["#7ba7cc", "#b0562f"] in _color_sequences(section)


def test_summary_reit_sits_before_other_unlisted(client, db):
    # Color positions in the tail: REIT first, then other unlisted
    # values by name, then 未分類 — regardless of bar order.
    _seed_holding(db, "1001", industry="REIT銘柄一覧", price=1000, shares=100)
    _seed_holding(db, "2001", industry="テストA業", price=2000, shares=100)
    _seed_holding(db, "3001", industry=None, price=800, shares=100)

    section = _section(client.get("/summary").text)

    # Value chart order: テストA業 (200000), REIT (100000),
    # 未分類 (80000). Colors by canonical position: テストA業 34,
    # REIT 33, 未分類 35.
    assert ["テストA業", REIT, UNCLASSIFIED] in _label_sequences(section)
    assert ["#2e8b8b", "#7ba7cc", "#66a03c"] in _color_sequences(section)


# --- Percentages --------------------------------------------------------


def test_summary_labels_carry_percentages(client, db):
    # Scenario totals: value 430000 (情報・通信業 200000, 銀行業
    # 150000, 未分類 80000, サービス業 0); count 5 stocks
    # (情報・通信業 2, the others 1 each).
    _seed_summary_scenario(db)

    section = _section(client.get("/summary").text)

    # Value basis: share of the total evaluation value, one decimal.
    assert "情報・通信業 46.5%" in section
    assert "銀行業 34.9%" in section
    assert "未分類 18.6%" in section
    assert "サービス業 0.0%" in section
    # Count basis: share of the total number of stocks.
    assert "情報・通信業 40.0%" in section
    assert "銀行業 20.0%" in section
    assert "未分類 20.0%" in section
    assert "サービス業 20.0%" in section


def test_summary_tooltip_shows_percentages(client, db):
    # The charts must configure their tooltips to include the share
    # (%), not only the raw value: a tooltip configuration has to be
    # part of the chart setup for the industry charts.
    _seed_summary_scenario(db)

    section = _section(client.get("/summary").text)

    # Scope to the script block that builds the industry charts: the
    # rest of the page carries unrelated scripts (the shared memo
    # tooltip in base.html among them).
    script = _industry_script(section)
    assert "tooltip" in script.lower()


def test_summary_tiny_industry_not_grouped_into_other(client, db):
    # 食料品 is 1000 of 201000 (0.5%): small, but it keeps its own
    # bar and axis label instead of being folded into 「その他」.
    _seed_holding(db, "1001", industry="銀行業", price=1000, shares=100)
    _seed_holding(db, "1002", industry="情報・通信業", price=1000, shares=100)
    _seed_holding(db, "1003", industry="食料品", price=10, shares=100)

    section = _section(client.get("/summary").text)

    assert "食料品 0.5%" in section
    for seq in _label_sequences(section):
        assert set(seq) == {"銀行業", "情報・通信業", "食料品"}
        assert "その他" not in seq


# --- Totals in the chart headings --------------------------------------


def _chart_heading_areas(body):
    """The page areas belonging to each chart, heading first.

    The value chart's area runs from its 「評価額ベース」 heading to
    the count chart's 「銘柄数ベース」 heading; the count chart's
    area runs from there to the chart script that follows the
    section. A basis total belongs to its chart only if it is
    rendered inside that chart's area.
    """
    section = _section(body)
    value_area, rest = section.split("評価額ベース", 1)[1].split(
        "銘柄数ベース", 1)
    count_area = rest.split("<script", 1)[0]
    return value_area, count_area


def test_summary_value_heading_shows_total_value(client, db):
    # Scenario totals: value 430000 across the four industries
    # (200000 + 150000 + 80000 + 0).
    _seed_summary_scenario(db)

    value_area, _ = _chart_heading_areas(client.get("/summary").text)

    # The total evaluation value sits with the value chart, in the
    # app's comma-separated money format.
    assert "430,000" in value_area


def test_summary_count_heading_shows_total_stocks(client, db):
    # Scenario totals: 5 distinct held codes.
    _seed_summary_scenario(db)

    _, count_area = _chart_heading_areas(client.get("/summary").text)

    # The total number of stocks sits with the count chart.
    assert re.search(r"5\s*(?:銘柄|件)", count_area)


def test_summary_heading_totals_follow_the_data(client, db):
    # A different portfolio: value 330000 (300000 + 3 x 10000) over
    # 4 distinct codes. The headings must show these totals, not
    # numbers fixed to one scenario.
    _seed_holding(db, "1001", industry="銀行業", price=3000, shares=100)
    for code in ("2001", "2002", "2003"):
        _seed_holding(db, code, industry="情報・通信業", price=100,
                      shares=100)

    value_area, count_area = _chart_heading_areas(
        client.get("/summary").text)

    assert "330,000" in value_area
    assert re.search(r"4\s*(?:銘柄|件)", count_area)
