"""Issue #1027 KPIカードのラベル変更。

- 「〇〇予想」の5枚から「予想」を外す（年間配当（税引き前）／
  年間配当（税引き後）／年間分配金／年間収入／月あたり収入）。
- 「優待体感額合計」は「優待 体感額合計」に区切りを入れる。
- カード名を参照する表示（「？」説明・補足の計算式・設定画面の
  目標ラベル）も新ラベルに揃える。
- カードID・保存済み設定（IDで持つ）は変えない。旧ラベルを含む
  保存値があっても画面を壊さない。
- KPIカード以外の「予想」（銘柄一覧の列「年間配当予想」等）は
  対象外で変えない。
"""
import json
import re

from conftest import seed_settings, seed_stock_holding

from app.core.kpi_cards import CARD_DEFINITIONS

RENAMED = {
    "annual_dividend_before_tax": "年間配当（税引き前）",
    "annual_dividend_after_tax": "年間配当（税引き後）",
    "annual_distribution": "年間分配金",
    "annual_income": "年間収入",
    "monthly_income": "月あたり収入",
    "benefit_value_total": "優待 体感額合計",
}
OLD_NAMES = (
    "年間配当予想（税引き前）", "年間配当予想（税引き後）",
    "年間分配金予想", "年間収入予想", "月あたり収入予想",
    "優待体感額合計",
)


def test_card_names_drop_yosou_and_space_benefit():
    by_id = {c["id"]: c["name"] for c in CARD_DEFINITIONS}
    for card_id, name in RENAMED.items():
        assert by_id[card_id] == name
    for name in by_id.values():
        assert "予想" not in name
    assert "優待体感額合計" not in by_id.values()


def test_help_texts_reference_new_names():
    helps = {c["id"]: c["help"] for c in CARD_DEFINITIONS}
    for help_text in helps.values():
        for old in OLD_NAMES:
            assert old not in help_text
    assert "年間配当（税引き前）から税金を引いた" in (
        helps["annual_dividend_after_tax"])
    assert "年間配当（税引き後）と年間分配金を合わせた" in (
        helps["annual_income"])
    assert "年間配当と優待 体感額合計を合わせ" in (
        helps["stock_benefit_yield"])
    # 1株配当が会社予想であること自体の説明は残す。
    assert "1株配当は会社予想です" in helps["annual_dividend_before_tax"]


def test_summary_and_settings_show_new_labels(client, db):
    seed_settings(db)
    seed_stock_holding(db)
    summary = client.get("/summary").text
    start = summary.index('class="kpis')
    region = summary[start:summary.index("<h2>", start)]
    names = re.findall(r'<div class="k">([^<]+)', region)
    for name in ("年間配当（税引き前）", "年間分配金",
                 "年間収入", "月あたり収入"):
        assert name in names
    for old in OLD_NAMES:
        assert old not in region
    settings = client.get("/settings").text
    assert "目標：年間配当（税引き前）（円）" in settings
    assert "目標：年間配当（税引き後）（円）" in settings
    rows = re.findall(
        r'data-kpi-card-id="([^"]+)"[^>]*>\s*<td>([^<]+)</td>', settings)
    by_id = dict(rows)
    for card_id, name in RENAMED.items():
        assert by_id[card_id] == name
    for old in OLD_NAMES:
        assert old not in settings


def test_stored_config_by_id_survives_rename(client, db):
    # 保存済み設定はカードIDだけを持つ。旧ラベルが混ざった保存値
    # でも、表示・並びはIDで決まり新ラベルで出る。
    seed_settings(db)
    seed_stock_holding(db)
    stored = {"columns": 3, "cards": [
        {"id": "benefit_value_total", "visible": True,
         "name": "優待体感額合計"},
        {"id": "annual_income", "visible": True,
         "name": "年間収入予想"},
    ]}
    db.execute(
        "INSERT INTO settings(key, value) VALUES (%s, %s)"
        " ON CONFLICT(key) DO UPDATE SET value = EXCLUDED.value",
        ("kpi_card_settings", json.dumps(stored)))
    db.commit()
    summary = client.get("/summary").text
    start = summary.index('class="kpis')
    region = summary[start:summary.index("<h2>", start)]
    names = re.findall(r'<div class="k">([^<]+)', region)
    assert names == ["優待 体感額合計", "年間収入"]
