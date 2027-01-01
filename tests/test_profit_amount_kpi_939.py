"""Issue #939 損益表記の損益額への統一と損益KPIカード4枚追加。

合意形（モック推奨案）:
- 列名全表＋フィルタ名＋ヒント・訂正プレビュー・端数の文言を
  「損益額」に統一し、「損益合計」→「損益合計額」、
  「損益率合計」→「損益合計率」（内部ID・キーは不変）。
- 新規4枚（保有株 損益額／損益率、投資信託 損益額／損益率）は
  定義順で損益合計額・損益合計率の直後、保存なし初期値は表示ON、
  保存済み設定では末尾・非表示で追加される。
- 保有なし・全て現在値未取得の金額は¥0、率は取得額0で「―」。
- 「？」の改行は句点「。」でそろえる（#937）。
- 補足は金額カードが件数、率カードが取得額。合計は内訳の和。
"""
import json
import re

from conftest import seed_settings, seed_stock_holding

NEW_IDS = [
    "stock_profit_amount", "stock_profit_rate",
    "trust_profit_amount", "trust_profit_rate",
]
NEW_NAMES = [
    "保有株 損益額", "保有株 損益率",
    "投資信託 損益額", "投資信託 損益率",
]


def _kpi_region(page):
    start = page.index('class="kpis')
    end = page.index("<h2>", start)
    return page[start:end]


def _cards(region):
    """(名前, 値, 補足) の一覧。"""
    return re.findall(
        r'<div class="k">([^<]+).*?<div class="v[^"]*">([^<]+)</div>'
        r'<div class="t">([^<]*)</div>',
        region, re.S,
    )


def _seed_trust(db, units=10000, base=20000, avg=16000):
    db.execute(
        "INSERT INTO investment_trusts(fund_name, broker, account_type,"
        " distribution_course, units, base_price_yen, base_date,"
        " avg_acquisition_amount_yen, monthly_distribution_yen)"
        " VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)",
        ("テストファンド", "テスト証券", "特定", "受取", units,
         base, "2026-12-20", avg, 1000),
    )
    db.commit()


def test_default_cards_include_new_four_after_totals(client, db):
    seed_settings(db)
    seed_stock_holding(db)  # 取得80,000 評価100,000 損益額+20,000
    _seed_trust(db)         # 取得16,000 評価20,000 損益額+4,000
    page = client.get("/summary").text
    cards = _cards(_kpi_region(page))
    names = [c[0] for c in cards]
    # 保存なし初期値：新規4枚は表示ONで、損益合計額の直後に並ぶ
    # （損益合計率は初期OFF）。
    i = names.index("損益合計額")
    assert names[i + 1:i + 5] == NEW_NAMES
    assert "損益合計" not in names
    assert "損益率合計" not in names
    by_name = {c[0]: c for c in cards}
    assert by_name["損益合計額"][1] == "¥+24,000"
    assert by_name["保有株 損益額"][1:] == ("¥+20,000", "保有 1件")
    assert by_name["保有株 損益率"][1:] == (
        "+25.0%", "取得額 ¥80,000")
    assert by_name["投資信託 損益額"][1:] == ("¥+4,000", "1ファンド")
    assert by_name["投資信託 損益率"][1:] == (
        "+25.0%", "取得額 ¥16,000")
    # 列名・フィルタ名は「損益額」（銘柄一覧側）。
    page = client.get("/").text
    assert '<label>損益額' in page
    assert 'data-sort="pnl"' in page and 'data-column-label="損益額"' in page
    assert 'data-sort="profit_yen">損益額</th>' in page
    assert ">損益</th>" not in page


def test_saved_config_appends_new_cards_hidden_at_end(client, db):
    seed_settings(db)
    seed_stock_holding(db)
    # 旧17枚の保存済み設定（損益合計だけ表示）。
    old_ids = [
        "evaluation_total", "stock_evaluation_total",
        "trust_evaluation_total", "profit_total", "profit_rate_total",
        "annual_dividend_before_tax", "annual_dividend_after_tax",
        "monthly_dividend_after_tax", "annual_distribution",
        "monthly_distribution", "annual_income", "monthly_income",
        "stock_dividend_yield", "average_dividend_yield",
        "average_acquisition_yield", "benefit_value_total",
        "stock_benefit_yield",
    ]
    stored = {"columns": 3, "cards": [
        {"id": cid, "visible": cid == "profit_total"}
        for cid in old_ids]}
    db.execute(
        "INSERT INTO settings(key, value) VALUES (%s, %s)",
        ("kpi_card_settings", json.dumps(stored)),
    )
    db.commit()
    # 表示は変わらない（改名だけ反映）。
    names = [c[0] for c in _cards(_kpi_region(client.get("/summary").text))]
    assert names == ["損益合計額"]
    page = client.get("/settings").text
    rows = re.findall(r'data-kpi-card-id="([^"]+)"', page)
    assert rows == old_ids + NEW_IDS
    switches = dict(re.findall(
        r'data-kpi-card-visible="([^"]+)"( checked)?', page))
    for cid in NEW_IDS:
        assert switches[cid] == ""
    assert "現在 21 枚中 1 枚を表示しています。" in page


def test_missing_price_excluded_and_zero_amounts(client, db):
    seed_settings(db)
    # 現在値未取得の保有だけ：金額は¥0、率は「―」。
    seed_stock_holding(
        db, code="8888", name="価格なし銘柄", avg_price=500,
        shares=100, price=None, dividend=None, benefit=None)
    cards = {c[0]: c for c in _cards(_kpi_region(client.get("/summary").text))}
    assert cards["保有株 損益額"][1] == "¥0"
    assert cards["保有株 損益額"][2] == (
        "保有 1件（現在値未取得 1件を除く）")
    assert cards["保有株 損益率"][1] == "―"
    assert cards["保有株 損益率"][2] == (
        "取得額 ¥0（現在値未取得 1件を除く）")
    # 投資信託なしも金額¥0・率「―」。
    assert cards["投資信託 損益額"][1:] == ("¥0", "0ファンド")
    assert cards["投資信託 損益率"][1:] == ("―", "取得額 ¥0")
    assert cards["損益合計額"][1] == "¥0"


def test_negative_amounts_and_rates_are_red(client, db):
    seed_settings(db)
    seed_stock_holding(db, avg_price=1000, price=800)  # -20,000
    _seed_trust(db, base=12000, avg=16000)             # -4,000
    region = _kpi_region(client.get("/summary").text)
    for name, value in (("保有株 損益額", "¥-20,000"),
                        ("保有株 損益率", "-20.0%"),
                        ("投資信託 損益額", "¥-4,000"),
                        ("投資信託 損益率", "-25.0%"),
                        ("損益合計額", "¥-24,000")):
        assert re.search(
            re.escape(name) + r'.*?<div class="v neg">'
            + re.escape(value) + r"</div>", region, re.S), name


def test_new_card_helps_break_after_period(client, db):
    seed_settings(db)
    seed_stock_holding(db)
    page = client.get("/summary").text
    for name in NEW_NAMES + ["損益合計額"]:
        m = re.search(
            re.escape(name) + r'.*?data-tip="([^"]*)"', page, re.S)
        assert m, name
        help_text = m.group(1)
        # 句点の後ろは改行か末尾で、読点の後ろで改行しない。
        for m2 in re.finditer("。", help_text):
            rest = help_text[m2.end():]
            assert rest == "" or rest.startswith("\n"), (name, help_text)
        assert "、\n" not in help_text and "、&#10;" not in help_text


def test_other_tables_use_profit_amount_label(client, db):
    seed_settings(db)
    seed_stock_holding(db)
    detail = client.get("/stocks/9999").text
    assert "<th class=\"num\">損益額</th>" in detail
    assert ">損益</th>" not in detail
    orders = client.get("/orders-and-stock-events").text
    assert 'data-sort="profit">損益額</th>' in orders
    assert "損益額は自動計算します" in orders
    assert "損益は自動計算します" not in orders
    assert "／損益額：" in orders
