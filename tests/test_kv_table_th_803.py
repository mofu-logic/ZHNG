"""Issue #803: 設定画面5表・部品見本2表を項目・値表の型へ寄せる。

合意した見え方（モック settings-kv-table-th-mock-803）:
- 項目名セルは th（行見出し、scope="row"）で、ラベルは th 内の
  label のまま残す。左列幅は既存の項目・値表と同じ kv-head
  （先頭行のみ、160px・最長項目名が超えれば広がる）。
- 設定画面の表は枠（tblwrap）あり。最大幅640pxは現行どおり。
- 部品見本のスイッチ・行操作セルは行見出し化のみで thead を足さない。
- スイッチの右端位置（右列の右端から14px）は現行どおり
  （描画側は tests_e2e/test_kv_table_th_803.py で固定）。
"""

from bs4 import BeautifulSoup

GENERAL_FIELDS = [
    "settings-tax_rate_pct",
    "settings-target_dividend_total",
    "settings-target_dividend_after_tax",
    "settings-target_monthly_dividend",
    "settings-target_yield_buy_pct",
    "settings-target_yield_now_pct",
    "settings-target_yield_portfolio_pct",
    "settings-benefit_deadline_alert_days",
]
SYSTEM_FIELDS = [
    "settings-log_retention_days",
    "settings-otel_enabled",
    "settings-otel_endpoint",
    "settings-swagger_enabled",
]
# 表の先頭行の項目（kv-head が付く行）
FIRST_ROW_FIELDS = {
    "settings-tax_rate_pct",
    "settings-benefit_deadline_alert_days",
    "settings-log_retention_days",
    "settings-otel_enabled",
    "settings-swagger_enabled",
}


def _soup(client, path):
    r = client.get(path)
    assert r.status_code == 200, path
    return BeautifulSoup(r.text, "html.parser")


def _assert_row_header(soup, field_id, *, first):
    label = soup.find("label", attrs={"for": field_id})
    assert label is not None, f"{field_id} の label がありません"
    cell = label.parent
    assert cell.name == "th", (
        f"{field_id} の項目名セルが th ではなく {cell.name} です"
    )
    assert cell.get("scope") == "row", f"{field_id} の th に scope=row がありません"
    classes = cell.get("class") or []
    if first:
        assert "kv-head" in classes, f"{field_id} の th に kv-head がありません"
    else:
        assert "kv-head" not in classes, f"{field_id} は先頭行でないのに kv-head があります"
    return cell


def test_settings_general_kv_tables(client):
    soup = _soup(client, "/settings?tab=general")
    for field_id in GENERAL_FIELDS:
        cell = _assert_row_header(
            soup, field_id, first=field_id in FIRST_ROW_FIELDS
        )
        wrap = cell.find_parent("div", class_="tblwrap")
        assert wrap is not None, f"{field_id} の表に枠（tblwrap）がありません"
        assert "maxw-640" in (wrap.get("class") or []), (
            f"{field_id} の枠に最大幅640px（maxw-640）がありません"
        )


def test_settings_system_kv_tables(client):
    soup = _soup(client, "/settings?tab=system")
    for field_id in SYSTEM_FIELDS:
        cell = _assert_row_header(
            soup, field_id, first=field_id in FIRST_ROW_FIELDS
        )
        wrap = cell.find_parent("div", class_="tblwrap")
        assert wrap is not None, f"{field_id} の表に枠（tblwrap）がありません"


def test_catalog_switch_kv_table(client):
    soup = _soup(client, "/component-catalog")
    on = _assert_row_header(soup, "catalog-switch-on", first=True)
    _assert_row_header(soup, "catalog-switch-off", first=False)
    table = on.find_parent("table")
    assert table.find("thead") is None, "スイッチ見本に thead が足されています"
    assert on.find_parent("div", class_="tblwrap") is not None


def test_catalog_row_actions_kv_table(client):
    soup = _soup(client, "/component-catalog")
    heads = [
        th for th in soup.find_all("th") if th.get_text(strip=True) == "見本の行"
    ]
    assert len(heads) == 1, "行操作セル見本の「見本の行」が th になっていません"
    head = heads[0]
    assert head.get("scope") == "row"
    assert "kv-head" in (head.get("class") or [])
    table = head.find_parent("table")
    assert table.find("thead") is None, "行操作セル見本に thead が足されています"
    assert head.find_parent("div", class_="tblwrap") is not None
