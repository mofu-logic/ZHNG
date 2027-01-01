"""Issue #780 KPIカードの品ぞろえ追加・表示切替・並べ替え・
1行表示項目数と、連動する配当目標の自動入力。

合意形（モックとIssueコメント）:
- 全21枚（#926で分配金・収入予想の3枚、#939で損益額／損益率の
  4枚を追加し、損益合計・損益率合計を改名）。#780の追加5枚は
  初期非表示。
- 設定画面は「KPI」と「KPIカード」に分け、KPI節に説明文は置かない。
- 配当額の3表示（年間・税引き前／年間・税引き後／月あたり）は
  1つの目標の換算で、どれを入力しても残りが埋まる。
- 目標の補足は「目標 X（達成率 Y%）」、未設定時は「目標未設定」。
- 1行の表示項目数は1〜5項目（既定3項目）で、設定値は最大として効く。
- 資産・費用画面の合計カードは対象外。
"""
import json
import re

from conftest import seed_settings, seed_stock_holding

CARD_ORDER = [
    "評価額合計",
    "保有株 評価額合計",
    "投資信託 評価額合計",
    "損益合計額",
    "損益合計率",
    "保有株 損益額",
    "保有株 損益率",
    "投資信託 損益額",
    "投資信託 損益率",
    "年間配当予想（税引き前）",
    "年間配当予想（税引き後）",
    "月あたり配当（税引き後）",
    "年間分配金予想",
    "月あたり分配金",
    "年間収入予想",
    "月あたり収入予想",
    "保有株 配当利回り",
    "平均配当利回り",
    "平均取得利回り",
    "優待体感額合計",
    "保有株 優待込み利回り",
]
NEW_CARDS = {
    "評価額合計", "損益合計率", "年間配当予想（税引き後）",
    "優待体感額合計", "保有株 優待込み利回り",
}
CARD_IDS = [
    "evaluation_total", "stock_evaluation_total",
    "trust_evaluation_total", "profit_total", "profit_rate_total",
    "stock_profit_amount", "stock_profit_rate",
    "trust_profit_amount", "trust_profit_rate",
    "annual_dividend_before_tax", "annual_dividend_after_tax",
    "monthly_dividend_after_tax", "annual_distribution",
    "monthly_distribution", "annual_income", "monthly_income",
    "stock_dividend_yield", "average_dividend_yield",
    "average_acquisition_yield", "benefit_value_total",
    "stock_benefit_yield",
]


def _kpi_region(page):
    start = page.index('class="kpis')
    end = page.index("<h2>", start)
    return page[start:end]


def _card_names(region):
    return re.findall(r'<div class="k">([^<]+)', region)


def _put_cards(client, columns=3, visible=None, order=None):
    order = order or CARD_IDS
    visible = visible if visible is not None else {
        cid for cid, name in zip(CARD_IDS, CARD_ORDER)
        if name not in NEW_CARDS
    }
    return client.put("/api/v1/settings/kpi-cards", json={
        "columns": columns,
        "cards": [{"id": cid, "visible": cid in visible}
                  for cid in order],
    })


def _seed_trust(db):
    db.execute(
        "INSERT INTO investment_trusts(fund_name, broker, account_type,"
        " distribution_course, units, base_price_yen, base_date,"
        " avg_acquisition_amount_yen, monthly_distribution_yen)"
        " VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)",
        ("テストファンド", "テスト証券", "特定", "受取", 10000,
         20000, "2026-12-20", 16000, 1000),
    )
    db.commit()


def test_summary_default_cards_in_mock_order(client, db):
    seed_settings(db)
    seed_stock_holding(db)
    _seed_trust(db)
    page = client.get("/summary").text
    region = _kpi_region(page)
    expected = [n for n in CARD_ORDER if n not in NEW_CARDS]
    assert _card_names(region) == expected
    assert "--kpi-columns: 3" in region
    assert "月あたり所得" not in region
    # 目標の補足は達成率を明記する（年間配当 4,000円 / 目標120万円）。
    assert "目標 ¥1,200,000（達成率 0.3%）" in region
    # 保有株評価額の補足は銘柄数ではなく保有件数。
    assert "保有 1件" in region


def test_settings_page_kpi_and_kpi_card_sections(client, db):
    seed_settings(db)
    seed_stock_holding(db)
    page = client.get("/settings").text
    assert "<h2>KPI</h2>" in page
    assert "<h2>KPIカード</h2>" in page
    for label in ("目標：年間配当予想（税引き前）（円）",
                  "目標：年間配当予想（税引き後）（円）",
                  "目標：月あたり配当（税引き後）（円）",
                  "目標：保有株 配当利回り（%）"):
        assert label in page, label
    assert "月あたり所得" not in page
    assert "自動算出" not in page
    monthly = re.search(
        r'<input[^>]*name="target_monthly_dividend"[^>]*>', page)
    assert monthly and "readonly" not in monthly.group(0)
    # KPIカード表：ヘッダーと21行、#780の追加5枚は初期OFF。
    assert "<th>カード名</th><th>補足</th>" in page
    assert "<th class=\"kpi-card-display-head\">表示</th><th></th>" in page
    rows = re.findall(
        r'data-kpi-card-id="([^"]+)"[^>]*>\s*<td>([^<]+)</td>', page)
    assert [name for _cid, name in rows] == CARD_ORDER
    assert [cid for cid, _name in rows] == CARD_IDS
    switches = re.findall(
        r'data-kpi-card-visible="([^"]+)"( checked)?', page)
    assert len(switches) == 21
    checked = {cid for cid, mark in switches if mark}
    assert checked == {
        cid for cid, name in zip(CARD_IDS, CARD_ORDER)
        if name not in NEW_CARDS
    }
    assert 'id="kpi-columns"' in page
    assert re.search(r'<option value="3" selected>3項目</option>', page)
    assert "現在 21 枚中 16 枚を表示しています。" in page


def test_kpi_cards_api_persists_order_visibility_columns(client, db):
    seed_settings(db)
    seed_stock_holding(db)
    order = list(reversed(CARD_IDS))
    visible = {"benefit_value_total", "stock_evaluation_total"}
    r = _put_cards(client, columns=5, visible=visible, order=order)
    assert r.status_code == 200, r.text
    assert r.json()["columns"] == 5
    region = _kpi_region(client.get("/summary").text)
    assert _card_names(region) == ["優待体感額合計", "保有株 評価額合計"]
    assert "--kpi-columns: 5" in region
    page = client.get("/settings").text
    rows = re.findall(r'data-kpi-card-id="([^"]+)"', page)
    assert rows == order
    assert "現在 21 枚中 2 枚を表示しています。" in page


def test_kpi_cards_api_rejects_invalid(client, db):
    seed_settings(db)
    assert _put_cards(client, columns=0).status_code == 422
    assert _put_cards(client, columns=6).status_code == 422
    dup = CARD_IDS[:-1] + [CARD_IDS[0]]
    assert _put_cards(client, order=dup).status_code == 422
    unknown = CARD_IDS[:-1] + ["unknown_card"]
    assert _put_cards(client, order=unknown).status_code == 422
    missing = CARD_IDS[:-1]
    assert _put_cards(client, order=missing).status_code == 422


def test_stored_cards_merge_missing_and_unknown(client, db):
    seed_settings(db)
    seed_stock_holding(db)
    stored = {
        "columns": 9,
        "cards": [
            {"id": "benefit_value_total", "visible": True},
            {"id": "unknown_card", "visible": True},
            {"id": "benefit_value_total", "visible": False},
            {"id": "stock_evaluation_total", "visible": True},
        ],
    }
    db.execute(
        "INSERT INTO settings(key, value) VALUES (%s, %s)",
        ("kpi_card_settings", json.dumps(stored)),
    )
    db.commit()
    region = _kpi_region(client.get("/summary").text)
    # 保存にある順で表示し、保存に無いカードは末尾へ非表示で足す。
    # 不正な項目数は既定の3項目に倒す。
    assert _card_names(region) == ["優待体感額合計", "保有株 評価額合計"]
    assert "--kpi-columns: 3" in region
    page = client.get("/settings").text
    rows = re.findall(r'data-kpi-card-id="([^"]+)"', page)
    assert rows[:2] == ["benefit_value_total", "stock_evaluation_total"]
    assert len(rows) == 21
    assert set(rows) == set(CARD_IDS)


def test_new_card_values_and_supplements(client, db):
    seed_settings(db)
    # 同じ銘柄を2口座で保有しても優待体感額は1回だけ数える。
    seed_stock_holding(db)
    db.execute(
        "INSERT INTO holdings(code, account_type, broker, avg_price,"
        " shares) VALUES (%s, %s, %s, %s, %s)",
        ("9999", "NISA", "テスト証券", 800, 100),
    )
    db.commit()
    _seed_trust(db)
    r = _put_cards(client, visible=set(CARD_IDS))
    assert r.status_code == 200, r.text
    region = _kpi_region(client.get("/summary").text)
    assert _card_names(region) == CARD_ORDER
    # 保有株評価額 200,000 + 投信 20,000。
    assert "¥220,000" in region
    # 損益 40,000 + 4,000、取得額 160,000 + 16,000 → +25.0%。
    assert "+25.0%" in region
    assert "取得額合計 ¥176,000" in region
    # 年間配当 8,000円、税引き後 8,000×(1-0.20315)=6,375円。
    assert "¥6,375" in region
    # 優待体感額は銘柄単位で1回だけ。
    assert "¥5,000" in region
    assert "体感額の入力済み 1／優待あり 1銘柄" in region
    # 優待込み利回り (8,000+5,000)/200,000 = 6.50%。
    assert "6.50%" in region
    # 分配金の補足は月あたり。
    assert "月あたり ¥1,000" in region
    assert "保有 2件" in region


def test_profit_rate_excludes_missing_price(client, db):
    seed_settings(db)
    seed_stock_holding(db)
    seed_stock_holding(
        db, code="8888", name="価格なし銘柄", avg_price=500,
        shares=100, price=None, dividend=None, benefit=None)
    r = _put_cards(client, visible=set(CARD_IDS))
    assert r.status_code == 200, r.text
    region = _kpi_region(client.get("/summary").text)
    # 現在値が無い保有は損益・取得額のどちらにも含めない。
    assert "取得額合計 ¥80,000" in region
    assert "現在値未取得 1件を除く" in region


def test_target_unset_supplement(client, db):
    seed_settings(db, target_dividend_total="0",
                  target_yield_buy="0", target_yield_now="0",
                  target_yield_portfolio="0")
    seed_stock_holding(db)
    region = _kpi_region(client.get("/summary").text)
    assert region.count("目標未設定") == 5
    assert "達成率" not in region


def test_settings_view_derives_after_tax_and_monthly(client, db):
    seed_settings(db)
    view = client.get("/api/v1/settings").json()
    # 1,200,000 × (1 - 0.20315) = 956,220、月あたり 79,685。
    assert view["target_dividend_after_tax"] == 956220
    assert view["target_monthly_dividend"] == 79685
    assert view["target_monthly_income"] == 79685


def test_assets_and_expenses_cards_untouched(client, db):
    seed_settings(db)
    for path in ("/assets", "/expenses"):
        page = client.get(path).text
        assert "kpis-configured" not in page
        assert "--kpi-columns" not in page
