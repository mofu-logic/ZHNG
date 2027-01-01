"""Issue #811: 資産・費用画面を分類節と項目行の表形式（案C）へ寄せる。

見出し行だけ紺で入力欄はすべて白地のセル。分類の見出し・説明・
小計は表の外、列名は項目名／金額／掛け金（年金資産）／
年額換算（費用）／操作、「＋」は表の最終行、削除は右端の操作列。
列名と重複する行内の「掛け金」「年額換算」文言は出さない。
"""
from bs4 import BeautifulSoup


def _soup(client, path):
    r = client.get(path)
    assert r.status_code == 200, r.text
    return BeautifulSoup(r.text, "html.parser")


def _tables(soup):
    return soup.select("table")


def _headers(table):
    return [th.get_text(strip=True) for th in table.select("thead th")]


def test_assets_page_table_form(client):
    soup = _soup(client, "/assets")
    tables = _tables(soup)
    # 資産の3分類＋年間収入（#1008）
    assert len(tables) == 4
    assert _headers(tables[0]) == ["項目名", "金額", "操作"]
    assert _headers(tables[1]) == ["項目名", "金額", "操作"]
    # 掛け金列は年金資産の表だけ
    assert _headers(tables[2]) == ["項目名", "金額", "掛け金", "操作"]
    assert _headers(tables[3]) == [
        "項目名", "タイプ", "内容", "開始時の年額", "操作"]
    for table in tables:
        wrap = table.parent
        assert "tblwrap" in wrap.get("class", [])
        assert "category-item-table" in wrap.get("class", [])
        # 入力欄は見出しセル（th）の中に入れない
        assert table.select("th input") == []
        # 「＋」は表の最終行の中
        last = table.select("tbody tr")[-1]
        assert "add-row" in last.get("class", [])
        assert last.select_one("button.asset-add") is not None
        # 縞: 2行目に alt
        rows = table.select("tbody tr[data-item-id]")
        if len(rows) >= 2:
            assert "alt" in rows[1].get("class", [])
    # 行内の「掛け金」ラベル文言は列名と重複するため出さない
    # （aria-label の「掛け金（円／月）」は残る）
    pension = tables[2]
    assert "掛け金" not in pension.select("tbody")[0].get_text()
    assert pension.select_one(
        'input[aria-label="iDeCoの掛け金（円／月）"]') is not None
    # 公的年金の入力行は列をまたがず、補助文は「？」ポップアップに
    # 入る（#865、#901）
    public_row = pension.select("tbody tr[data-item-id]")[0]
    assert public_row.select_one("td[colspan]") is None
    assert len(public_row.select("td")) == 4
    tip = public_row.select_one(".help").get("data-tip") or ""
    assert "65歳時点の受給見込額：年額換算" in tip
    assert "（小計に含めません）" in tip
    # 削除不可の項目（株）には削除ボタンが無く、削除可（銀行預金）にはある
    assert soup.select_one('button[aria-label="株を削除する"]') is None
    assert soup.select_one(
        'button[aria-label="銀行預金を削除する"]') is not None


def test_assets_empty_category_keeps_add_row(client):
    # 現金資産の項目をすべて消すと、空状態文言と見出し行＋「＋」の表が残る
    view = client.get("/api/v1/asset-items").json()
    cash = [c for c in view["categories"] if c["key"] == "cash"][0]
    for item in cash["items"]:
        r = client.delete(f"/api/v1/asset-items/{item['id']}")
        assert r.status_code == 204, r.text
    soup = _soup(client, "/assets")
    assert "項目はまだありません。" in soup.get_text()
    cash_table = _tables(soup)[1]
    assert _headers(cash_table) == ["項目名", "金額", "操作"]
    rows = cash_table.select("tbody tr")
    assert len(rows) == 1
    assert rows[0].select_one("button.asset-add") is not None


def test_expenses_page_table_form(client):
    soup = _soup(client, "/expenses")
    tables = _tables(soup)
    # 分類ごとに表がある（生活費・住居費・個別費用・税・社会保険）
    assert len(tables) == 3
    for table in (tables[0], tables[2]):
        assert _headers(table) == ["項目名", "金額", "年額換算", "操作"]
    # 住居費・個別費用は項目名・タイプ・内容・開始時の年額（#854）
    assert _headers(tables[1]) == [
        "項目名", "タイプ", "内容", "開始時の年額", "操作"]
    for table in tables:
        wrap = table.parent
        assert "category-item-table" in wrap.get("class", [])
        assert table.select("th input") == []
        last = table.select("tbody tr")[-1]
        assert "add-row" in last.get("class", [])
        assert last.select_one("button.expense-add") is not None
    table = tables[2]  # 税・社会保険（初期項目がある側）
    rows = table.select("tbody tr[data-item-id]")
    assert "alt" in rows[1].get("class", [])
    # 行内の「年額換算」文言は列名と重複するため出さず、額だけ出す
    annual = table.select_one("[data-annual-for]")
    assert annual is not None
    assert "年額換算" not in annual.get_text()
    assert annual.get_text(strip=True).endswith("円")
    # 削除は右端の操作列
    first = rows[0]
    assert first.select("td")[-1].select_one(
        "button.delbtn") is not None
