"""Issue #956: 配当・優待マスタ画面の削除と共通View・優待表示モード。

- /master とメニュー項目、優待だけを登録する入口（POST）は無い。
- 保有銘柄一覧と購入候補は stock_list_view から取り出し、
  現在値・指標の読み口は LATERAL＋OFFSET 0 のまま。
- 表示モード（通常／優待）は画面ごとに覚え、列の表示は
  画面×モードごとに Cookie 保存する（サーバ初期描画に反映）。
- 優待更新日は優待の事実が実際に変わったときだけ進む。
"""
import re
from datetime import datetime

from conftest import seed_stock_holding

from app.config import JST
from app.services import apply_benefit_status_always, register_candidate


def _seed_candidate(db, code="8888", name="候補銘柄", status="あり"):
    db.execute(
        "INSERT INTO stocks(code, name, market) VALUES (%s, %s, '東証')",
        (code, name))
    db.execute("INSERT INTO candidates(code) VALUES (%s)", (code,))
    db.execute(
        "INSERT INTO benefits(code, benefit_status, benefit_desc,"
        " benefit_record_months, benefit_official_url)"
        " VALUES (%s, %s, '食事優待券', %s, 'https://example.invalid/b')",
        (code, status, [6, 12]))
    db.execute(
        "INSERT INTO daily_snapshots(code, snap_date, close_price,"
        " dividend_forecast, dividend_disc_date)"
        " VALUES (%s, '2026-01-05', 2000, 60, '2026-01-04')", (code,))
    db.commit()


def _table(page, table_id):
    m = re.search(
        rf'<table[^>]*\bid="{table_id}"[^>]*>.*?</table>', page, re.S)
    assert m, table_id
    return m.group(0)


def _headers(page, table_id):
    return [re.sub(r"<[^>]+>", "", inner).strip()
            for _attrs, inner in re.findall(
                r"<th\b([^>]*)>(.*?)</th>", _table(page, table_id), re.S)]


# ------------------------------------------------- マスタ画面の削除

def test_master_screen_and_entry_are_gone(client, db):
    seed_stock_holding(db)
    assert client.get("/master").status_code == 404
    assert client.get("/master/rows").status_code == 404
    page = client.get("/").text
    sidebar = page[page.index('id="sidebar"'):]
    assert "配当・優待マスタ" not in sidebar
    # 優待だけを登録する入口は残さない。
    r = client.post("/api/v1/dividend-benefits",
                    json={"code": "7777", "benefit_status": "あり"})
    assert r.status_code in (404, 405)
    r = client.get("/api/v1/dividend-benefits")
    assert r.status_code in (404, 405)
    # 既存銘柄の優待の取得・編集は残る（保有・候補・銘柄詳細用）。
    assert client.get("/api/v1/dividend-benefits/9999").status_code == 200


# ------------------------------------------------- 共通View

def test_stock_list_view_unions_and_hides_created_on(client, db):
    seed_stock_holding(db)
    _seed_candidate(db)
    # 優待だけの銘柄（保有でも候補でもない）。
    db.execute(
        "INSERT INTO stocks(code, name) VALUES ('7777', '優待だけ銘柄')")
    db.execute(
        "INSERT INTO benefits(code, benefit_status, benefit_desc,"
        " created_on) VALUES ('7777', 'あり', 'カタログ', '2026-01-01')")
    db.commit()
    rows = {r["code"]: r for r in db.execute(
        "SELECT * FROM stock_list_view").fetchall()}
    assert set(rows) == {"9999", "8888", "7777"}
    # 保有かどうかは保有合計株数で分かり、専用列は持たない
    # （Issue #962。保有画面は holdings との結合で絞る）。
    assert "is_holding" not in rows["9999"]
    assert rows["9999"]["total_shares"] == 100
    assert not rows["9999"]["is_candidate"]
    assert rows["8888"]["is_candidate"]
    assert rows["8888"]["total_shares"] is None
    assert not rows["7777"]["is_candidate"]
    assert rows["7777"]["total_shares"] is None
    assert rows["8888"]["benefit_record_months"] == [6, 12]
    assert rows["8888"]["benefit_official_url"]
    assert "created_on" not in rows["7777"]
    assert rows["7777"]["benefit_updated_on"] is None
    # 保有は保有銘柄一覧に、候補は購入候補に出る。
    # 優待だけの銘柄はどちらの一覧にも出ない（割り切り）。
    holdings_page = client.get("/").text
    candidates_page = client.get("/candidates").text
    assert "テスト銘柄" in holdings_page
    assert "候補銘柄" in candidates_page
    assert "優待だけ銘柄" not in holdings_page
    assert "優待だけ銘柄" not in candidates_page


def test_list_queries_use_view_and_lateral_fence(db):
    from app.core import candidates
    from app.routes.pages import dashboard

    assert "stock_list_view" in dashboard._SELECT_SQL
    assert "LEFT JOIN LATERAL" in dashboard._SELECT_SQL
    assert "OFFSET 0" in dashboard._SELECT_SQL

    captured = []

    class _Cursor:
        def fetchall(self):
            return []

    class _Conn:
        def execute(self, sql, params=()):
            captured.append(sql)
            return _Cursor()

    candidates.list_candidate_rows(_Conn())
    candidates.candidates_at_target(_Conn())
    for sql in captured:
        assert "stock_list_view" in sql
        assert "LEFT JOIN LATERAL" in sql
        assert "OFFSET 0" in sql


# ------------------------------------------------- 表示モードと列

def test_holdings_benefit_columns_and_mode_tabs(client, db):
    seed_stock_holding(db)
    db.execute(
        "UPDATE benefits SET benefit_desc='自社製品',"
        " benefit_record_months=%s,"
        " benefit_official_url='https://example.invalid/h'"
        " WHERE code='9999'", ([3, 9],))
    db.commit()
    page = client.get("/").text
    headers = _headers(page, "holdings")
    for label in ("優待", "権利確定月", "優待内容", "優待体感額",
                  "優待込み利回り", "優待更新日", "操作"):
        assert label in headers
    # 優待更新日は操作のすぐ左（行の右側）。
    assert headers[-2:] == ["優待更新日", "操作"]
    assert "登録日" not in headers
    assert "1株配当（会社予想）" not in headers
    assert "配当予想の開示日" not in headers
    # 表示モードのタブ（通常が初期選択）。
    assert 'data-display-mode="normal"' in page
    assert 'data-display-mode="benefit"' in page
    # 優待内容の横の公式リンクと権利確定月の表示。
    assert "3月・9月" in page
    assert 'href="https://example.invalid/h"' in page
    assert ">公式</a>" in page
    assert 'data-edit-benefit="9999"' in page
    assert "優待を編集" in page
    # 既存行の優待更新日は空で「―」。
    assert "―" in _table(page, "holdings")


def test_holdings_benefit_mode_cookie_hides_kpi_and_trusts(client, db):
    seed_stock_holding(db)
    client.cookies.set("mode_holdings", "benefit")
    page = client.get("/").text
    assert re.search(r'id="holdings-kpis"[^>]*\bhidden\b', page)
    assert re.search(r'id="investment-trusts-section"[^>]*\bhidden\b',
                     page)
    # 列の初期表示はモード定義どおりサーバ描画に反映される
    # （口座は優待モードで隠れ、優待更新日は出る）。
    style = re.search(
        r'<style id="holdings-column-style">(.*?)</style>', page, re.S)
    assert style
    headers = _headers(page, "holdings")
    hidden_idx = {int(n) for n in re.findall(
        r"#holdings (?:th|td):nth-child\((\d+)\)", style.group(1))}
    assert headers.index("口座") + 1 in hidden_idx
    assert headers.index("優待更新日") + 1 not in hidden_idx
    assert headers.index("操作") + 1 not in hidden_idx


def test_saved_columns_cookie_applies_per_mode(client, db):
    seed_stock_holding(db)
    # 通常モードで「証券会社」を隠して保存した状態。
    client.cookies.set("columns_holdings_normal", "broker")
    page = client.get("/").text
    headers = _headers(page, "holdings")
    style = re.search(
        r'<style id="holdings-column-style">(.*?)</style>', page, re.S)
    hidden_idx = {int(n) for n in re.findall(
        r"#holdings (?:th|td):nth-child\((\d+)\)", style.group(1))}
    assert headers.index("証券会社") + 1 in hidden_idx
    # 優待モード側の保存には影響しない（モードごとに保存）。
    client.cookies.set("mode_holdings", "benefit")
    page = client.get("/").text
    style = re.search(
        r'<style id="holdings-column-style">(.*?)</style>', page, re.S)
    hidden_idx = {int(n) for n in re.findall(
        r"#holdings (?:th|td):nth-child\((\d+)\)", style.group(1))}
    # 証券会社は優待モード定義でも隠れるが、保存由来ではない。
    # 優待モードで通常は出る「権利確定月」は出たまま。
    assert headers.index("権利確定月") + 1 not in hidden_idx


def test_invalid_mode_and_columns_cookies_fall_back(client, db):
    seed_stock_holding(db)
    client.cookies.set("mode_holdings", "bogus")
    client.cookies.set("columns_holdings_normal", "code,name,bogus")
    page = client.get("/").text
    headers = _headers(page, "holdings")
    style = re.search(
        r'<style id="holdings-column-style">(.*?)</style>', page, re.S)
    hidden_idx = {int(n) for n in re.findall(
        r"#holdings (?:th|td):nth-child\((\d+)\)", style.group(1))}
    # 固定列（銘柄コード・銘柄名）は保存値でも隠せない。
    assert headers.index("銘柄コード") + 1 not in hidden_idx
    assert headers.index("銘柄名") + 1 not in hidden_idx
    assert not re.search(r'id="holdings-kpis"[^>]*\bhidden\b', page)


def test_candidates_columns_mode_and_csv(client, db):
    _seed_candidate(db)
    page = client.get("/candidates").text
    headers = _headers(page, "candidates")
    assert "1株配当（会社予想）" not in headers
    assert "配当予想の開示日" not in headers
    for label in ("優待", "権利確定月", "優待内容", "優待体感額",
                  "優待込み利回り", "方針", "優先度", "優待更新日",
                  "操作"):
        assert label in headers
    assert headers[-2:] == ["優待更新日", "操作"]
    assert 'data-display-mode="benefit"' in page
    assert "6月・12月" in page
    # 体感額未入力は「―」（¥0にしない）。
    assert "¥0" not in _table(page, "candidates")
    # CSVには配当の2項目が残る。
    csv_text = client.get("/candidates/export.csv").content.decode(
        "utf-8-sig")
    assert "1株配当（会社予想）" in csv_text
    assert "配当予想の開示日" in csv_text


# ------------------------------------------------- 優待の状態フィルタ

def test_benefit_status_filter_holdings_and_candidates(client, db):
    seed_stock_holding(db)  # 9999 優待あり
    seed_stock_holding(db, code="9998", name="未設定銘柄", benefit=None)
    _seed_candidate(db, code="8888", status="未設定")
    _seed_candidate(db, code="8887", name="あり候補", status="あり")
    rows = client.get(
        "/holdings/rows", params={"benefit_status": "未設定"}).text
    assert "未設定銘柄" in rows and "テスト銘柄" not in rows
    rows = client.get(
        "/candidates/rows", params={"benefit_status": "未設定"}).text
    assert "候補銘柄" in rows and "あり候補" not in rows
    # 旧「優待ありのみ」の保存値・URLは「あり」として効く。
    rows = client.get("/candidates/rows", params={"benefit": "1"}).text
    assert "あり候補" in rows and "候補銘柄" not in rows
    page = client.get("/candidates").text
    assert "優待ありのみ" not in page
    assert "優待の状態" in page
    assert "優待の状態" in client.get("/").text


# ------------------------------------------------- 優待更新日

def test_benefit_updated_on_advances_only_on_fact_change(client, db):
    seed_stock_holding(db)
    db.execute(
        "UPDATE benefits SET benefit_updated_on='2026-01-01',"
        " benefit_desc='旧内容' WHERE code='9999'")
    db.commit()
    today = datetime.now(JST).date().isoformat()
    # 同じ値での保存では進めない。
    r = client.put("/api/v1/dividend-benefits/9999", json={
        "benefit_status": "あり", "benefit_desc": "旧内容",
        "benefit_value": 5000})
    assert r.status_code == 200
    assert r.json()["benefit_updated_on"] == "2026-01-01"
    assert "created_on" not in r.json()
    # 実際に変わったら当日へ進む。
    r = client.put("/api/v1/dividend-benefits/9999",
                   json={"benefit_desc": "新内容"})
    assert r.json()["benefit_updated_on"] == today


def test_benefit_memo_and_auto_create_do_not_advance(client, db):
    seed_stock_holding(db)
    db.execute(
        "UPDATE benefits SET benefit_updated_on='2026-01-01'"
        " WHERE code='9999'")
    db.commit()
    r = client.put("/api/v1/benefit-memos/9999",
                   json={"memo": "手続きメモ"})
    assert r.status_code in (200, 201)
    row = db.execute(
        "SELECT benefit_updated_on FROM benefits WHERE code='9999'"
    ).fetchone()
    assert row["benefit_updated_on"].isoformat() == "2026-01-01"
    # 候補登録に伴う優待レコードの自動作成では進めない。
    register_candidate(db, "6666", "東証", "新規候補")
    db.commit()
    row = db.execute(
        "SELECT benefit_updated_on FROM benefits WHERE code='6666'"
    ).fetchone()
    assert row["benefit_updated_on"] is None


def test_apply_status_always_advances_only_on_change(db):
    seed_stock_holding(db)
    db.execute(
        "UPDATE benefits SET benefit_updated_on='2026-01-01'"
        " WHERE code='9999'")
    db.commit()
    apply_benefit_status_always(db, "9999", "あり")
    db.commit()
    row = db.execute(
        "SELECT benefit_updated_on FROM benefits WHERE code='9999'"
    ).fetchone()
    assert row["benefit_updated_on"].isoformat() == "2026-01-01"
    apply_benefit_status_always(db, "9999", "廃止")
    db.commit()
    row = db.execute(
        "SELECT benefit_updated_on FROM benefits WHERE code='9999'"
    ).fetchone()
    assert row["benefit_updated_on"] == datetime.now(JST).date()


def test_benefit_updated_on_sort_puts_blank_first(client, db):
    seed_stock_holding(db)
    seed_stock_holding(db, code="9998", name="日付あり銘柄")
    db.execute(
        "UPDATE benefits SET benefit_updated_on='2026-06-01'"
        " WHERE code='9998'")
    db.execute(
        "UPDATE benefits SET benefit_updated_on=NULL WHERE code='9999'")
    db.commit()
    rows = client.get("/holdings/rows", params={
        "sort": "benefit_updated_on", "dir": "asc"}).text
    assert rows.index("テスト銘柄") < rows.index("日付あり銘柄")
