"""Issue #901: 公的年金の補助文を「？」ポップアップに変える。

- 補助文の行は作らない。入力行の形式・列幅は変えない
  （項目名／金額／掛け金／操作の4セル、単位は「円／月」だけ）。
- 修正した文言（万円表記を外した「65歳時点の受給見込額：
  年額換算 ○○円／年（小計に含めません）」）は、既存の
  「？」ツールチップ（help_tip、共有popover）の data-tip に入れる。
  年額換算が65歳時点の額であることと、小計に含めないことは残す。
- 名前付き保存済みの資産表示（/assets/categories）も同じ形。
"""
from bs4 import BeautifulSoup


def _assert_help_popup(html):
    soup = BeautifulSoup(html, "html.parser")
    row = soup.select_one("tr[data-kind='public_pension']")
    assert row is not None
    # 補助文の行は無い
    assert soup.select_one("tr.pension-note-row") is None
    assert soup.select_one("[data-pension-annual]") is None
    # 入力行は従来どおり4セルで列をまたがない
    cells = row.find_all("td", recursive=False)
    assert len(cells) == 4
    assert all(c.get("colspan") is None for c in cells)
    units = [s.get_text(strip=True) for s in row.select(".asset-unit")]
    assert units == ["円／月"]
    # 「？」は金額セルにあり、文言は data-tip に入る
    help_tip = cells[1].select_one(".help")
    assert help_tip is not None
    assert help_tip.get_text(strip=True) == "?"
    assert help_tip.get("aria-describedby") == "tooltip-popover"
    # カードは「？」の左端揃えで右側へ出す（#903）
    assert help_tip.get("class") == ["help", "tip-right"]
    tip = help_tip.get("data-tip") or ""
    assert tip.startswith("65歳時点の受給見込額：年額換算 ")
    assert tip.endswith("円／年（小計に含めません）")
    assert "万円" not in tip


def test_public_pension_note_is_help_popup(client):
    r = client.get("/assets")
    assert r.status_code == 200, r.text
    _assert_help_popup(r.text)


def test_saved_state_pension_note_same_form(client):
    items = []
    view = client.get("/api/v1/asset-items").json()
    for cat in view["categories"]:
        for item in cat["items"]:
            items.append({
                "category": cat["key"],
                "kind": item["kind"],
                "name": item["name"],
                "amount_yen": item["amount_yen"],
                "monthly_contribution_yen":
                    item["monthly_contribution_yen"],
            })
    created = client.post("/api/v1/saved-asset-states",
                          json={"name": "確認用", "items": items})
    assert created.status_code == 201, created.text
    r = client.get("/assets/categories",
                   params={"saved_state_id": created.json()["id"]})
    assert r.status_code == 200, r.text
    _assert_help_popup(r.text)
