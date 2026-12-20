"""配当・優待マスタ画面の是正（画面仕様 docs/screens/master.md）。

仕様の正本は docs/screens/master.md と DESIGN.md（利回りの表記は
第12節、銘柄コードの入力の型は部品の型）。本ファイルは次の5点を
固定する:

1. 一覧表に「利回り（現在値）」と「優待込み（現在値）」の2列が
   ある。計算は保有銘柄一覧と同じ考え方（1株配当÷現在値、
   （配当＋優待体感額）÷現在値）。価格（daily_snapshots の最新終値、
   保有銘柄一覧の現在値と同じ出所）が無い銘柄は両列とも「―」。
2. 行の操作に「削除」がある（編集の隣）。保有している銘柄は
   ボタンが見えたまま無効化され、API（DELETE
   /api/v1/dividend-benefits/{code}）でも削除が拒否される
   （409）。保有していない銘柄は削除できる（204）。
3. 主アクション「配当・優待マスタに追加」はフィルタ群より上
   （表の塊の外・上）にあり、件数表示は表直上のツールバー行の
   左端にある（共通スクリプトが .tbltoolbar へ移す前提として、
   件数表示は .tblwrap の直前の要素の単独の子であること）。
4. 優待の状態フィルタ（id="mf-benefit-status" のセレクト）が
   新設され、選択肢は未設定／なし／あり／廃止。サーバ側で
   絞り込み（GET /master/rows?benefit_status=…）、部分更新で
   差し替わる（ADR-008）。benefits 行が無い銘柄は「未設定」
   として扱う（現行の表示・ソートと同じ）。
5. 追加フォームの銘柄コード入力に共通の型「銘柄コードの入力」
   を適用する: GET /api/v1/stocks/resolve/{code} で名前解決し
   （解決表示は id="master-add-preview"）、引けないコードでは
   追加の確定ボタンを押せない（初期状態は無効）。

注: 2 のエンドポイント・状態コード、4 のパラメータ名と
セレクトの id、5 の解決表示の id は、仕様書に明記がないため
既存の型（候補・証券会社の DELETE、mf- 接頭辞、保有銘柄一覧の
holding-add-preview）に合わせて本テストで定義した。
"""
import re
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
MASTER = REPO_ROOT / "web" / "app" / "templates" / "master.html"


def _seed(db, code, name, dividend=40, benefit_status="あり",
          benefit_value=60, price=1000, held_shares=None,
          with_benefit_row=True):
    db.execute(
        "INSERT INTO stocks(code, name, market) VALUES (%s, %s, '東証')",
        (code, name),
    )
    db.execute(
        "INSERT INTO dividend_benefits(code, dividend_forecast,"
        " dividend_auto) VALUES (%s, %s, %s)",
        (code, dividend, dividend),
    )
    if with_benefit_row:
        db.execute(
            "INSERT INTO benefits(code, benefit_status, benefit_value)"
            " VALUES (%s, %s, %s)",
            (code, benefit_status, benefit_value),
        )
    if price is not None:
        db.execute(
            "INSERT INTO daily_snapshots(code, snap_date, close_price)"
            " VALUES (%s, '2026-12-01', %s)",
            (code, price),
        )
    if held_shares is not None:
        db.execute(
            "INSERT INTO holdings(code, account_type, avg_price, shares)"
            " VALUES (%s, '特定', 800, %s)",
            (code, held_shares),
        )
    db.commit()


def _headers(page):
    thead = page[page.index("<thead>"):page.index("</thead>")]
    return [re.sub(r"<[^>]+>", "", h).strip()
            for h in re.findall(r"<th[^>]*>(.*?)</th>", thead, re.S)]


def _row(page, code):
    for tr in re.findall(r"<tr>.*?</tr>", page, re.S):
        if f"quote/{code}" in tr:
            return tr
    raise AssertionError(f"銘柄 {code} の行が見つかりません")


def _cells(row_html):
    return [re.sub(r"<[^>]+>", "", c).strip()
            for c in re.findall(r"<td[^>]*>(.*?)</td>", row_html, re.S)]


def _button(page_or_row, attr, code):
    m = re.search(
        rf"<button[^>]*{attr}=\"{code}\"[^>]*>(.*?)</button>",
        page_or_row, re.S)
    assert m is not None, f"{attr}=\"{code}\" のボタンがありません"
    return m


# ------------------------------------------------------------ 1. 利回り列

def test_master_has_yield_columns_after_benefit_desc(client, db):
    _seed(db, "4001", "利回り銘柄")
    page = client.get("/master").text
    headers = _headers(page)
    assert "利回り（現在値）" in headers, headers
    assert "優待込み（現在値）" in headers, headers
    # 列順は画面仕様の列挙どおり: 優待内容の後、操作の前。
    assert headers.index("優待内容") < headers.index("利回り（現在値）")
    assert headers.index("利回り（現在値）") < headers.index("優待込み（現在値）")
    assert headers.index("優待込み（現在値）") == len(headers) - 2


def test_master_yield_values_use_current_price(client, db):
    # #327の定義: 優待体感額は受け取る総額とし、保有がない前提で
    # 単元100株を仮定する: 1株配当40円・優待体感額60円・現在値
    # 1000円なら (40×100＋60)÷(1000×100) = 4.06%。
    _seed(db, "4001", "利回り銘柄", dividend=40, benefit_value=60,
          price=1000, held_shares=1)
    page = client.get("/master").text
    headers = _headers(page)
    cells = _cells(_row(page, "4001"))
    assert cells[headers.index("利回り（現在値）")] == "4.00%"
    assert cells[headers.index("優待込み（現在値）")] == "4.06%"


def test_master_yield_is_dash_without_price(client, db):
    _seed(db, "4002", "価格なし銘柄", price=None)
    page = client.get("/master").text
    headers = _headers(page)
    cells = _cells(_row(page, "4002"))
    assert cells[headers.index("利回り（現在値）")] == "―"
    assert cells[headers.index("優待込み（現在値）")] == "―"


def test_master_rows_fragment_has_yield_values(client, db):
    # 部分更新（/master/rows）で差し替わる行にも利回りが入る。
    _seed(db, "4001", "利回り銘柄", dividend=40, benefit_value=60,
          price=1000, held_shares=1)
    _seed(db, "4002", "価格なし銘柄", price=None)
    frag = client.get("/master/rows").text
    headers = _headers(client.get("/master").text)
    cells = _cells(_row(frag, "4001"))
    assert cells[headers.index("利回り（現在値）")] == "4.00%"
    assert cells[headers.index("優待込み（現在値）")] == "4.06%"
    cells = _cells(_row(frag, "4002"))
    assert cells[headers.index("利回り（現在値）")] == "―"
    assert cells[headers.index("優待込み（現在値）")] == "―"


# ------------------------------------------------------------ 2. 削除

def test_master_row_has_delete_button_next_to_edit(client, db):
    _seed(db, "4001", "未保有銘柄")
    row = _row(client.get("/master").text, "4001")
    edit = _button(row, "data-edit-benefit", "4001")
    delete = _button(row, "data-delete-benefit", "4001")
    assert delete.group(1).strip() == "削除"
    # 編集の隣（同じ操作セルで編集より後）。
    assert row.index(edit.group(0)) < row.index(delete.group(0))
    # 保有していない銘柄の削除ボタンは有効。
    assert "disabled" not in delete.group(0)


def test_master_row_delete_button_disabled_when_held(client, db):
    _seed(db, "4001", "保有銘柄", held_shares=100)
    row = _row(client.get("/master").text, "4001")
    delete = _button(row, "data-delete-benefit", "4001")
    # 隠さず表示したまま無効化する（型どおり）。
    assert delete.group(1).strip() == "削除"
    assert "disabled" in delete.group(0)


def test_master_rows_fragment_delete_button_state(client, db):
    _seed(db, "4001", "保有銘柄", held_shares=100)
    _seed(db, "4002", "未保有銘柄")
    frag = client.get("/master/rows").text
    held = _button(_row(frag, "4001"), "data-delete-benefit", "4001")
    assert "disabled" in held.group(0)
    unheld = _button(_row(frag, "4002"), "data-delete-benefit", "4002")
    assert "disabled" not in unheld.group(0)


def test_delete_master_api_removes_unheld(client, db):
    _seed(db, "4001", "未保有銘柄")
    r = client.delete("/api/v1/dividend-benefits/4001")
    assert r.status_code == 204, r.text
    assert client.get("/api/v1/dividend-benefits/4001").status_code == 404
    codes = [b["code"] for b in client.get(
        "/api/v1/dividend-benefits").json()]
    assert "4001" not in codes


def test_delete_master_api_rejects_held(client, db):
    _seed(db, "4001", "保有銘柄", held_shares=100)
    r = client.delete("/api/v1/dividend-benefits/4001")
    assert r.status_code == 409, r.text
    assert r.json().get("detail")
    # 拒否された行は残る。
    assert client.get("/api/v1/dividend-benefits/4001").status_code == 200


def test_delete_master_api_not_found(client, db):
    r = client.delete("/api/v1/dividend-benefits/4009")
    assert r.status_code == 404, r.text


# ------------------------------------------------------------ 3. 配置

def test_master_add_form_is_above_filters(client, db):
    _seed(db, "4001", "銘柄")
    page = client.get("/master").text
    assert page.index('id="master-add-form"') < page.index(
        'class="filters"'), (
        "主アクション（追加フォーム）はフィルタ群より上に置く")


def test_master_count_is_sole_child_before_table_wrap(client, db):
    # 件数表示は表直上のツールバー行（.tbltoolbar）の左端に置く
    # （候補画面と同じ静的な形。tests/test_toolbar_count_
    # placement.py がこの配置を固定する）。
    _seed(db, "4001", "銘柄")
    page = client.get("/master").text
    assert re.search(
        r"<div class=\"tbltoolbar\"><span class=\"fcount\" id=\"mf-count\">"
        r"データ数：1件</span></div>\s*<div class=\"tblwrap\"",
        page), "件数表示が表の塊の直前のツールバー行の左端に置かれていません"


# ------------------------------------------------- 4. 優待の状態フィルタ

def _seed_statuses(db):
    _seed(db, "5001", "優待あり銘柄", benefit_status="あり")
    _seed(db, "5002", "優待なし銘柄", benefit_status="なし")
    _seed(db, "5003", "優待廃止銘柄", benefit_status="廃止")
    _seed(db, "5004", "優待未設定銘柄", benefit_status="未設定")
    _seed(db, "5005", "優待行なし銘柄", with_benefit_row=False)


def _row_codes(fragment):
    return re.findall(r"quote/(\d{4})", fragment)


def test_master_page_has_benefit_status_filter(client, db):
    _seed_statuses(db)
    page = client.get("/master").text
    m = re.search(
        r"<select[^>]*id=\"mf-benefit-status\"[^>]*>(.*?)</select>",
        page, re.S)
    assert m is not None, "優待の状態フィルタ（セレクト）がありません"
    options = [re.sub(r"<[^>]+>", "", o).strip()
               for o in re.findall(r"<option[^>]*>(.*?)</option>",
                                    m.group(1), re.S)]
    options = [o for o in options if o]  # 絞り込みなし用の空選択肢は除く
    assert options == ["未設定", "なし", "あり", "廃止"], options


def test_rows_benefit_status_filter(client, db):
    _seed_statuses(db)
    base = "/master/rows"
    assert _row_codes(client.get(
        base, params={"benefit_status": "あり"}).text) == ["5001"]
    assert _row_codes(client.get(
        base, params={"benefit_status": "なし"}).text) == ["5002"]
    assert _row_codes(client.get(
        base, params={"benefit_status": "廃止"}).text) == ["5003"]
    # benefits 行が無い銘柄も「未設定」として絞り込める。
    assert _row_codes(client.get(
        base, params={"benefit_status": "未設定"}).text) == ["5004", "5005"]
    # 未指定は全件。
    assert _row_codes(client.get(base).text) == [
        "5001", "5002", "5003", "5004", "5005"]


def test_rows_benefit_status_filter_combines_with_dividend(client, db):
    _seed_statuses(db)
    _seed(db, "5006", "廃止で配当なし", dividend=0,
          benefit_status="廃止")
    frag = client.get("/master/rows", params={
        "benefit_status": "廃止", "dividend": "1"}).text
    assert _row_codes(frag) == ["5003"]


def test_master_script_wires_benefit_status_filter():
    src = MASTER.read_text(encoding="utf-8")
    assert "mf-benefit-status" in src
    # 部分更新のリクエストに状態フィルタを含める配線がある。
    assert "benefit_status" in src
    assert "/master/rows" in src


# ------------------------------------------------- 5. 銘柄コードの入力

def test_master_add_form_uses_stock_resolve(client, db):
    page = client.get("/master").text
    assert "/api/v1/stocks/resolve/" in page, (
        "追加フォームが名前解決エンドポイントへ配線されていません")
    assert 'id="master-add-preview"' in page, (
        "解決した銘柄名の表示欄がありません")


def test_master_add_submit_disabled_until_resolved(client, db):
    page = client.get("/master").text
    form = page[page.index('id="master-add-form"'):]
    form = form[:form.index("</form>")]
    m = re.search(r"<button[^>]*type=\"submit\"[^>]*>(.*?)</button>",
                  form, re.S)
    assert m is not None
    assert m.group(1).strip() == "配当・優待マスタに追加"
    assert "disabled" in m.group(0), (
        "名前解決できるまで追加の確定ボタンは押せないはずです")


# ------------------------------------------- レビュー要対応（往復1回目）

def _seed_divergent(db, code, name, forecast, auto, price=1000):
    """dividend_forecast と dividend_auto が食い違う行を投入する。"""
    db.execute(
        "INSERT INTO stocks(code, name, market) VALUES (%s, %s, '東証')",
        (code, name),
    )
    db.execute(
        "INSERT INTO dividend_benefits(code, dividend_forecast,"
        " dividend_auto) VALUES (%s, %s, %s)",
        (code, forecast, auto),
    )
    db.execute(
        "INSERT INTO benefits(code, benefit_status, benefit_value)"
        " VALUES (%s, 'あり', 0)",
        (code,),
    )
    if price is not None:
        db.execute(
            "INSERT INTO daily_snapshots(code, snap_date, close_price)"
            " VALUES (%s, '2026-12-01', %s)",
            (code, price),
        )
    db.commit()


def test_rows_dividend_filter_uses_auto_priority(client, db):
    # 表示・利回り・ソートと同じく dividend_auto 優先（無ければ
    # dividend_forecast）で「配当あり」を判定する。
    _seed_divergent(db, "6001", "自動のみ配当", forecast=0, auto=50)
    _seed_divergent(db, "6002", "自動ゼロ予想あり", forecast=50, auto=0)
    _seed_divergent(db, "6004", "自動なし予想あり", forecast=50, auto=None)
    frag = client.get("/master/rows", params={"dividend": "1"}).text
    assert _row_codes(frag) == ["6001", "6004"], _row_codes(frag)


def test_master_delete_button_uses_delbtn_class(client, db):
    _seed(db, "4001", "未保有銘柄")
    row = _row(client.get("/master").text, "4001")
    delete = _button(row, "data-delete-benefit", "4001")
    assert 'class="delbtn"' in delete.group(0), delete.group(0)
    assert "rowbtn" not in delete.group(0), delete.group(0)


def test_master_refresh_does_not_clear_tbody_before_fetch():
    src = MASTER.read_text(encoding="utf-8")
    assert "mfTbody.innerHTML = ''" not in src
    assert 'mfTbody.innerHTML = ""' not in src
    # 応答が返ってから原子的に差し替える方式であること。
    assert "mfTbody.innerHTML = html" in src
