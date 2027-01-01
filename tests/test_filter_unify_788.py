"""Issue #788 束4: 数値フィルタの2行1枠への統一。

合意した仕様（モック huirutatong-yi-motuku）:
- 保有銘柄一覧: 利回り種別セレクトを廃止し、取得利回り／
  配当利回り／優待込み利回りを上限・下限2行1枠で表の列順に
  並べ、複数条件はAND。1行目は検索／方針／口座／証券会社／
  売却候補のみ／損益、改行して2行目に利回り3枠と
  「フィルタをクリア」。
- 購入候補: 配当利回り・PER（会社予想）・PBR・自己資本比率を
  2行1枠へ寄せる。1行目は到達のみ／優待ありのみ／方針／
  優先度、改行して2行目に数値フィルタ群と「フィルタをクリア」。
- 保存済みフィルタ移行: 保有の旧形式（yield_type＋
  yield_min/yield_max）は種別に応じて対応する枠へ読み替え、
  新旧両方ある場合は新キー優先で旧キーは効かせない。
  購入候補のキーは変えずそのまま復元する。無効な保存値は
  条件なし／初期状態へ落とす。旧形式のURL指定も同じ移行。
  URL明示指定は保存値より優先する。
"""
import re
from pathlib import Path
from urllib.parse import quote, urlencode

from conftest import seed_dividend, seed_settings

REPO_ROOT = Path(__file__).resolve().parent.parent
TEMPLATES = REPO_ROOT / "web" / "app" / "templates"
APP_CSS = REPO_ROOT / "web" / "app" / "static" / "app.css"


def _seed(db):
    seed_settings(db)
    rows = [
        # code, name, account, broker, avg, shares, price, div, benefit
        # 1111: 取得5.0% 配当4.0% 優待込み9.0%
        # 2222: 取得2.0% 配当2.5% 優待込み2.5%
        # 3333: すべて0%
        ("1111", "アルファ工業", "特定", "A証券", 800, 100, 1000, 40, 5000),
        ("2222", "ベータ食品", "NISA", "B証券", 1500, 200, 1200, 30, 0),
        ("3333", "ガンマ薬品", "特定", "A証券", 500, 50, 500, 0, 0),
    ]
    for code, name, account, broker, avg, shares, price, div, benefit in rows:
        db.execute(
            "INSERT INTO stocks(code, name, market) VALUES (%s, %s, '東証')",
            (code, name),
        )
        db.execute(
            "INSERT INTO holdings(code, account_type, broker, avg_price,"
            " shares) VALUES (%s, %s, %s, %s, %s)",
            (code, account, broker, avg, shares),
        )
        db.execute(
            "INSERT INTO daily_snapshots(code, snap_date, close_price)"
            " VALUES (%s, '2026-12-01', %s)",
            (code, price),
        )
        seed_dividend(db, code, div)
        db.execute(
            "INSERT INTO benefits(code, benefit_status, benefit_value)"
            " VALUES (%s, 'あり', %s)",
            (code, benefit),
        )
    db.execute("INSERT INTO brokers(name) VALUES ('A証券'), ('B証券')")
    db.commit()


def _codes(fragment):
    return re.findall(r'<td class="code">.*?>(\d{4})<', fragment, re.S)


def _rows(client, **params):
    r = client.get("/stocks/holdings/rows", params=params)
    assert r.status_code == 200, r.text
    return _codes(r.text)


def _cookie(params):
    return quote(urlencode(params, doseq=True), safe="")


def _tbody(page, tbody_id):
    return page.split(f'id="{tbody_id}"')[1].split("</tbody>")[0]


def _input_value(page, element_id):
    tag = re.search(
        rf'<input[^>]*id="{element_id}"[^>]*>', page).group(0)
    match = re.search(r'value="([^"]*)"', tag)
    return match.group(1) if match else ""


# ------------------------------------------------- 保有: 新キーの絞り込み

def test_rows_each_yield_range_filters(client, db):
    _seed(db)
    assert _rows(client, ybuy_min="4") == ["1111"]
    assert _rows(client, ybuy_max="3") == ["2222", "3333"]
    assert _rows(client, ynow_min="3") == ["1111"]
    assert _rows(client, ynow_max="3") == ["2222", "3333"]
    assert _rows(client, ybnow_min="5") == ["1111"]
    assert _rows(client, ybnow_max="3") == ["2222", "3333"]


def test_rows_multiple_yield_conditions_are_and(client, db):
    _seed(db)
    assert _rows(client, ybuy_min="4", ynow_min="3",
                 ybnow_min="5") == ["1111"]
    # 1111は取得を満たすが配当上限で落ち、2222は配当上限を
    # 満たすが取得下限で落ちる（AND）。
    assert _rows(client, ybuy_min="4", ynow_max="3") == []


def test_rows_legacy_yield_params_migrate(client, db):
    _seed(db)
    # yield_type省略は配当利回り。
    assert _rows(client, yield_min="3") == ["1111"]
    assert _rows(client, yield_type="ynow", yield_max="3") == [
        "2222", "3333"]
    assert _rows(client, yield_type="ybuy", yield_min="4") == ["1111"]
    assert _rows(client, yield_type="ybnow", yield_min="5") == ["1111"]


def test_rows_new_keys_win_over_legacy(client, db):
    _seed(db)
    # 新キー（取得下限4）だけが効き、旧キー（配当上限3）は
    # 二重に効かない。
    assert _rows(client, ybuy_min="4", yield_type="ynow",
                 yield_max="3") == ["1111"]


def test_rows_invalid_yield_values_fall_back(client, db):
    _seed(db)
    assert _rows(client, ynow_min="abc") == ["1111", "2222", "3333"]
    assert _rows(client, ynow_min="inf") == ["1111", "2222", "3333"]
    assert _rows(client, ynow_max="nan") == ["1111", "2222", "3333"]
    # 種別が無効な旧形式は条件なしへ落とす。
    assert _rows(client, yield_type="unknown",
                 yield_min="99") == ["1111", "2222", "3333"]


# ------------------------------------------- 保有: 保存済み・URLの移行

def test_dashboard_saved_legacy_filter_restores_into_frame(client, db):
    _seed(db)
    client.cookies.set(
        "filter_holdings",
        _cookie([("yield_type", "ybuy"), ("yield_min", "4")]))
    page = client.get("/").text
    assert _codes(_tbody(page, "holdings-tbody")) == ["1111"]
    assert _input_value(page, "f-ybuy-min") == "4"
    assert _input_value(page, "f-ynow-min") == ""
    assert _input_value(page, "f-ybnow-min") == ""


def test_dashboard_saved_legacy_without_type_is_dividend(client, db):
    _seed(db)
    client.cookies.set("filter_holdings", _cookie([("yield_min", "3")]))
    page = client.get("/").text
    assert _codes(_tbody(page, "holdings-tbody")) == ["1111"]
    assert _input_value(page, "f-ynow-min") == "3"


def test_dashboard_saved_new_and_legacy_uses_new_only(client, db):
    _seed(db)
    client.cookies.set(
        "filter_holdings",
        _cookie([("ybuy_min", "4"), ("yield_type", "ynow"),
                 ("yield_max", "3")]))
    page = client.get("/").text
    assert _codes(_tbody(page, "holdings-tbody")) == ["1111"]
    assert _input_value(page, "f-ybuy-min") == "4"
    assert _input_value(page, "f-ynow-max") == ""


def test_dashboard_invalid_saved_yield_falls_back(client, db):
    _seed(db)
    client.cookies.set("filter_holdings", _cookie([("ynow_min", "abc")]))
    page = client.get("/").text
    assert _codes(_tbody(page, "holdings-tbody")) == [
        "1111", "2222", "3333"]
    assert _input_value(page, "f-ynow-min") == ""


def test_dashboard_url_legacy_beats_saved_and_migrates(client, db):
    _seed(db)
    client.cookies.set("filter_holdings", _cookie([("q", "2222")]))
    page = client.get(
        "/?yield_type=ybnow&yield_min=5").text
    assert _codes(_tbody(page, "holdings-tbody")) == ["1111"]
    assert _input_value(page, "f-ybnow-min") == "5"
    assert _input_value(page, "f-q") == ""


# ------------------------------------------------------- 画面の形（保有）

def test_dashboard_filter_layout_and_wiring():
    text = (TEMPLATES / "dashboard.html").read_text()
    assert "f-yield-type" not in text
    assert "yield_type" not in text
    order = ["f-q", "f-policy-checks", "f-account", "f-broker",
             "f-funding", "f-pnl", "filter-break",
             "f-ybuy-max", "f-ybuy-min",
             "f-ynow-max", "f-ynow-min",
             "f-ybnow-max", "f-ybnow-min", "f-clear"]
    positions = [text.index(f'id="{i}"') if i != "filter-break"
                 else text.index("filter-break") for i in order]
    assert positions == sorted(positions), order
    for label in ("取得利回り（%）", "配当利回り（%）",
                  "優待込み利回り（%）"):
        assert label in text
    assert text.count("filter-item filter-range") >= 3
    assert text.count("filter-row filter-row-end") >= 3
    for key in ("ybuy_min", "ybuy_max", "ynow_min", "ynow_max",
                "ybnow_min", "ybnow_max"):
        assert f"params.set('{key}'" in text, key
    # クリアは6つの数値入力を空へ戻す。
    clear = text.split("fclear.addEventListener")[1].split("querySelectorAll")[0]
    for element_id in ("f-ybuy-min", "f-ybuy-max", "f-ynow-min",
                       "f-ynow-max", "f-ybnow-min", "f-ybnow-max"):
        assert element_id in text
    assert "fybuyMin" in clear and "fybnowMax" in clear
    # 旧キーの保存特例は残らない。
    base = (TEMPLATES / "base.html").read_text()
    assert "yield_type" not in base
    # 改行の型は共通CSSに定義がある。
    assert ".filter-break" in APP_CSS.read_text()


# ------------------------------------------------------- 購入候補

def _seed_candidates(db):
    seed_settings(db)
    for code in ("1111", "2222"):
        db.execute(
            "INSERT INTO stocks(code, name, market)"
            " VALUES (%s, %s, '東証')", (code, f"銘柄{code}"))
        db.execute("INSERT INTO candidates(code) VALUES (%s)", (code,))
    db.commit()


def test_candidates_saved_numeric_filter_restores(client, db):
    _seed_candidates(db)
    client.cookies.set(
        "filter_candidates",
        _cookie([("yield_min", "3"), ("per_max", "10"),
                 ("pbr_min", "0.5"), ("equity_max", "60")]))
    page = client.get("/candidates").text
    assert _input_value(page, "cf-yield-min") == "3"
    assert _input_value(page, "cf-per-max") == "10"
    assert _input_value(page, "cf-pbr-min") == "0.5"
    assert _input_value(page, "cf-equity-max") == "60"


def test_candidates_invalid_saved_numeric_falls_back(client, db):
    _seed_candidates(db)
    client.cookies.set(
        "filter_candidates", _cookie([("per_min", "abc")]))
    page = client.get("/candidates").text
    assert _input_value(page, "cf-per-min") == ""
    assert "1111" in _tbody(page, "candidates-tbody")
    assert "2222" in _tbody(page, "candidates-tbody")


def test_candidates_filter_layout_and_wiring():
    text = (TEMPLATES / "candidates.html").read_text()
    order = ["cf-reached", "cf-benefit-status", "cf-policy", "cf-priority",
             "filter-break",
             "cf-yield-max", "cf-yield-min",
             "cf-per-max", "cf-per-min",
             "cf-pbr-max", "cf-pbr-min",
             "cf-equity-max", "cf-equity-min", "cf-clear"]
    positions = [text.index(f'id="{i}"') if i != "filter-break"
                 else text.index("filter-break") for i in order]
    assert positions == sorted(positions), order
    for label in ("配当利回り（%）", "PER（会社予想）", "PBR",
                  "自己資本比率（%）"):
        assert label in text
    # 旧形（項目名＋下限／上限を別チップに並べる形）は残らない。
    for old in ("配当利回り 下限", "配当利回り 上限",
                "PER（会社予想） 下限", "PBR 下限",
                "自己資本比率 下限"):
        assert old not in text, old
    assert text.count("filter-item filter-range") >= 4
    assert text.count("filter-row filter-row-end") >= 4
