"""Industry breakdown charts on /summary （業種別比率グラフ）.

Agreed spec (Issue #73): the summary page shows two pie charts of the
current holdings broken down by industry (stocks.industry), because a
single basis hides part of the picture:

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
  are drawn with Chart.js, and use the DESIGN.md industry palette
  (section 7: 10 categorical colors).

The aggregation lives in services.industry_breakdown(conn), returning
one row per industry as a dict with keys "industry", "value" and
"count". The price store is deliberately not pinned down: the seeds
put the same price into price_points (latest row) and
daily_snapshots (latest close), so the tests verify the arithmetic of
"latest price x shares" whichever store the implementation reads.
"""
from app import services

UNCLASSIFIED = "未分類"
SECTION_HEADING = "業種別比率"

# DESIGN.md section 7: the 10 categorical colors for industry shares.
PALETTE = [
    "#20304d", "#38557f", "#4a7fb5", "#7ba7cc", "#2e8b8b",
    "#66a03c", "#d99a2b", "#b0562f", "#7a5fa0", "#71809a",
]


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


# --- Summary page -----------------------------------------------------


def test_summary_has_industry_section_at_the_end(client, db):
    _seed_summary_scenario(db)

    r = client.get("/summary")

    assert r.status_code == 200
    assert SECTION_HEADING in r.text
    # The section is the last one on the page, after 配当予想の変化.
    assert r.text.index(SECTION_HEADING) > r.text.index("配当予想の変化")


def test_summary_industry_charts_use_chartjs_and_palette(client, db):
    _seed_summary_scenario(db)

    body = client.get("/summary").text

    assert SECTION_HEADING in body
    section = body[body.index(SECTION_HEADING):]
    # Two pie charts (value basis and count basis), drawn with Chart.js.
    assert section.count("<canvas") >= 2
    assert "new Chart" in section
    # Colors come from the DESIGN.md industry palette: with four
    # groups on the chart, at least four palette colors show up.
    assert sum(1 for c in PALETTE if c in section) >= 4


def test_summary_industry_charts_carry_both_bases_data(client, db):
    _seed_summary_scenario(db)

    body = client.get("/summary").text

    assert SECTION_HEADING in body
    section = body[body.index(SECTION_HEADING):]
    # Both bases are labelled, and every group label is in the data.
    assert "評価額" in section
    assert "銘柄数" in section
    for label in ("情報・通信業", "銀行業", "サービス業", UNCLASSIFIED):
        assert label in section
    # Value-basis totals (latest price x shares, summed per industry).
    assert "200000" in section  # 情報・通信業: 1000x100 + 2000x50
    assert "150000" in section  # 銀行業: 500x300
    assert "80000" in section   # 未分類: 800x100


def test_summary_value_chart_notes_price_less_stocks(client, db):
    # The scenario has one price-less held code (4001, サービス業):
    # it is invisible on the value chart, so the chart must say so,
    # with the count.
    _seed_summary_scenario(db)

    body = client.get("/summary").text

    assert SECTION_HEADING in body
    section = body[body.index(SECTION_HEADING):]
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

    assert SECTION_HEADING in body
    section = body[body.index(SECTION_HEADING):]
    assert "価格未取得" in section
    assert "2件" in section


def test_summary_no_note_when_all_prices_fetched(client, db):
    _seed_holding(db, "1001", industry="情報・通信業", price=1000, shares=100)
    _seed_holding(db, "2001", industry="銀行業", price=500, shares=300)

    body = client.get("/summary").text

    assert SECTION_HEADING in body
    section = body[body.index(SECTION_HEADING):]
    assert "価格未取得" not in section
