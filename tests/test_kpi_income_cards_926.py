"""Issue #926 KPIカードの分配金・収入予想の追加と改名。

- 「分配金1年分期待値」は「年間分配金予想」に改名し、内部IDは
  annual_distribution のまま。
- 新規「月あたり分配金」「年間収入予想」「月あたり収入予想」を
  加えて全21枚（#939で損益4枚追加）。定義上の並びは年間分配金予想 → 月あたり分配金 →
  年間収入予想 → 月あたり収入予想で、初期表示はモックの並び。
- 年間収入予想＝年間配当予想（税引き後）＋年間分配金予想、
  月あたり収入予想＝月あたり配当（税引き後）＋月あたり分配金。
  分配金欄が空のファンドは0円として扱い、受取／再投資を
  区別しない。目標は持たせない。
- 月あたり分配金の補足は「分配金あり x／y ファンド」とし、
  補足・「？」文案で空欄を強調しない。
- 保存済み設定がある場合は新規カードを末尾へ非表示で追加する。
"""
import json
import re

from conftest import seed_settings, seed_stock_holding

OLD_IDS = [
    "evaluation_total", "stock_evaluation_total",
    "trust_evaluation_total", "profit_total", "profit_rate_total",
    "annual_dividend_before_tax", "annual_dividend_after_tax",
    "monthly_dividend_after_tax", "annual_distribution",
    "stock_dividend_yield", "average_dividend_yield",
    "average_acquisition_yield", "benefit_value_total",
    "stock_benefit_yield",
]
NEW_IDS = ["monthly_distribution", "annual_income", "monthly_income"]


def _kpi_region(page):
    start = page.index('class="kpis')
    end = page.index("<h2>", start)
    return page[start:end]


def _card_names(region):
    return re.findall(r'<div class="k">([^<]+)', region)


def _seed_trust(db, name, course, monthly):
    db.execute(
        "INSERT INTO investment_trusts(fund_name, broker, account_type,"
        " distribution_course, units, base_price_yen, base_date,"
        " avg_acquisition_amount_yen, monthly_distribution_yen)"
        " VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)",
        (name, "テスト証券", "特定", course, 10000,
         20000, "2026-12-20", 16000, monthly),
    )
    db.commit()


def _seed_all(db):
    seed_settings(db)
    # 年間配当予想 40円×100株=4,000円、税引き後 3,187.4円、
    # 月あたり 265.6円。
    seed_stock_holding(db)
    # 分配金は受取1,000円＋再投資500円、空欄のファンドは0円。
    _seed_trust(db, "受取ファンド", "受取", 1000)
    _seed_trust(db, "再投資ファンド", "再投資", 500)
    _seed_trust(db, "分配金なしファンド", "再投資", None)


def test_default_cards_include_income_in_mock_order(client, db):
    _seed_all(db)
    region = _kpi_region(client.get("/summary").text)
    names = _card_names(region)
    assert "分配金1年分期待値" not in names
    segment = names[names.index("月あたり配当（税引き後）"):]
    assert segment[:5] == [
        "月あたり配当（税引き後）", "年間分配金予想",
        "月あたり分配金", "年間収入予想", "月あたり収入予想",
    ]
    # 年間分配金予想 1,500×12、補足は月あたりを維持する。
    assert "¥18,000" in region
    assert "月あたり ¥1,500" in region
    # 月あたり分配金と、空欄を強調しない件数の補足。
    assert "分配金あり 2／3 ファンド" in region
    # 年間収入予想 3,187.4+18,000、月あたり収入予想 265.6+1,500。
    assert "¥21,187" in region
    assert "配当（税引き後） ¥3,187＋分配金 ¥18,000" in region
    assert "¥1,766" in region
    assert "配当（税引き後） ¥266＋分配金 ¥1,500" in region
    # 新規カードの「？」は税引き後で足すことと再投資を含むことを
    # 明示し、空欄を強調しない。
    chunks = region.split('<div class="kpi">')
    by_name = {}
    for chunk in chunks:
        m = re.match(r'<div class="k">([^<]+)', chunk)
        if m:
            by_name[m.group(1)] = chunk
    for name in ("月あたり分配金", "年間収入予想", "月あたり収入予想"):
        assert "未入力" not in by_name[name]
        assert "再投資" in by_name[name]
    assert "税引き後" in by_name["年間収入予想"]
    assert "税引き後" in by_name["月あたり収入予想"]


def test_settings_lists_21_cards_with_new_visible(client, db):
    _seed_all(db)
    page = client.get("/settings").text
    rows = re.findall(
        r'data-kpi-card-id="([^"]+)"[^>]*>\s*<td>([^<]+)</td>', page)
    assert len(rows) == 21
    ids = [cid for cid, _name in rows]
    assert ids[ids.index("annual_distribution"):] == [
        "annual_distribution", "monthly_distribution",
        "annual_income", "monthly_income",
        "stock_dividend_yield", "average_dividend_yield",
        "average_acquisition_yield", "benefit_value_total",
        "stock_benefit_yield",
    ]
    assert dict(rows)["annual_distribution"] == "年間分配金予想"
    switches = dict(re.findall(
        r'data-kpi-card-visible="([^"]+)"( checked)?', page))
    for cid in NEW_IDS:
        assert switches[cid] == " checked"
    assert "現在 21 枚中 16 枚を表示しています。" in page



def test_stored_old_config_appends_new_hidden_at_end(client, db):
    _seed_all(db)
    stored = {
        "columns": 3,
        "cards": [{"id": cid, "visible": True} for cid in OLD_IDS],
    }
    db.execute(
        "INSERT INTO settings(key, value) VALUES (%s, %s)",
        ("kpi_card_settings", json.dumps(stored)),
    )
    db.commit()
    names = _card_names(_kpi_region(client.get("/summary").text))
    # 改名は保存済み設定でも効き、新規カードは表示されない
    # （#939の損益4枚も末尾へ非表示で足る）。
    assert "年間分配金予想" in names
    for name in ("月あたり分配金", "年間収入予想", "月あたり収入予想",
                 "保有株 損益額", "保有株 損益率",
                 "投資信託 損益額", "投資信託 損益率"):
        assert name not in names
    page = client.get("/settings").text
    rows = re.findall(r'data-kpi-card-id="([^"]+)"', page)
    assert rows == OLD_IDS + [
        "stock_profit_amount", "stock_profit_rate",
        "trust_profit_amount", "trust_profit_rate",
    ] + NEW_IDS
    switches = dict(re.findall(
        r'data-kpi-card-visible="([^"]+)"( checked)?', page))
    for cid in NEW_IDS:
        assert switches[cid] == ""
