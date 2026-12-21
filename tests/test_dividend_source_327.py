"""Issue #327: 配当の出所の統一と優待込み利回りの定義。

配当の出所はその後 Issue #577 で「最新開示の配当予想」に
一元化された（マスタの二列は削除）。ここでは利回り・年間配当
予想額・KPI がその配当で計算されることと、優待込み利回りの
定義を固定する。優待込みの前提株数は Issue #586 で保有合計
株数（保有が無ければ100株）に統一され、配当予想が無い銘柄の
配当利回りは空欄（平均から除外）、優待だけある銘柄の優待込み
は配当0として計算する。価格が無い銘柄のマスタ利回りは None
（表示「―」）。
"""
import re

import pytest

from conftest import seed_dividend, seed_settings


def _seed_holding_with_dividends(
    conn,
    code="9999",
    name="テスト銘柄",
    avg_price=800,
    shares=100,
    price=1000,
    dividend=50,
    benefit=5000,
    dividend_row=True,
):
    """配当予想（最新開示）を入れるシード。"""
    conn.execute(
        "INSERT INTO stocks(code, name, market) VALUES (%s, %s, %s)",
        (code, name, "東証"),
    )
    conn.execute(
        "INSERT INTO holdings(code, account_type, avg_price, shares)"
        " VALUES (%s, '特定', %s, %s)",
        (code, avg_price, shares),
    )
    if price is not None:
        conn.execute(
            "INSERT INTO daily_snapshots(code, snap_date, close_price)"
            " VALUES (%s, '2026-12-01', %s)",
            (code, price),
        )
    if dividend_row and dividend is not None:
        seed_dividend(conn, code, dividend)
    elif dividend_row and benefit is None:
        conn.execute(
            "INSERT INTO benefits(code) VALUES (%s)", (code,))
    if benefit is not None:
        conn.execute(
            "INSERT INTO benefits(code, benefit_status, benefit_value)"
            " VALUES (%s, %s, %s)",
            (code, "あり" if benefit else "未設定", benefit),
        )
    conn.commit()


def _row_num_cells(body, name):
    """銘柄名を含む行の <td class="num"> セルの表示文字列を順に返す。"""
    idx = body.find(name)
    assert idx != -1, f"行が見つかりません: {name}"
    end = body.find("</tr>", idx)
    assert end != -1
    row = body[idx:end]
    return re.findall(r'<td class="num[^"]*"[^>]*>([^<]*)</td>', row)


# ダッシュボードの数値セル順（dashboard_rows.html）:
# 現在値, 平均取得単価, 株数, 評価額, 損益, 損益率,
# 利回り（買値）, 利回り（現在値）, 年間配当予想, 優待体感額, 優待込み
_Y_BUY, _Y_NOW, _DIV_AMT, _YB_NOW = 6, 7, 8, 10


def _kpi_value(body, label):
    idx = body.find(label)
    assert idx != -1, f"KPI ラベルが見つかりません: {label}"
    v_start = body.find('<div class="v">', idx)
    assert v_start != -1, f"KPI の値が見つかりません: {label}"
    v_end = body.find("</div>", v_start)
    return body[v_start + len('<div class="v">'):v_end].strip()


# --- A. ダッシュボード: 最新開示の配当予想 -----------------------------------


def test_dashboard_uses_latest_dividend(client, db):
    seed_settings(db)
    # avg 800 / price 1000 / shares 100 / benefit 5000
    # 配当50なら 買値6.25%・現在値5.00%・配当5,000・優待込み10.00%
    _seed_holding_with_dividends(db, dividend=50)
    body = client.get("/").text
    cells = _row_num_cells(body, "テスト銘柄")
    assert cells[_Y_BUY] == "6.25%"
    assert cells[_Y_NOW] == "5.00%"
    assert cells[_DIV_AMT] == "5,000"
    assert cells[_YB_NOW] == "10.00%"


def test_dashboard_kpi_uses_latest_dividend(client, db):
    seed_settings(db)
    _seed_holding_with_dividends(db, dividend=50)
    body = client.get("/").text
    # 年間配当予想 = 50 × 100株、評価額 = 1000 × 100株
    assert _kpi_value(body, "年間配当予想（税引き前）") == "¥5,000"
    assert _kpi_value(body, "平均配当利回り（現在値ベース）") == "5.00%"
    assert _kpi_value(body, "平均配当利回り（買値ベース）") == "6.25%"
    assert _kpi_value(body, "配当利回り（評価額ベース）") == "5.00%"


def test_dashboard_yield_filter_uses_latest_dividend(client, db):
    seed_settings(db)
    # 現在値利回り: forecast では 4.00%、auto では 5.00%。
    # 下限 4.5% のフィルタは auto で計算すれば通る。
    _seed_holding_with_dividends(db, dividend=50)
    body = client.get(
        "/holdings/rows?yield_type=ynow&yield_min=4.5").text
    assert "テスト銘柄" in body
    cells = _row_num_cells(body, "テスト銘柄")
    assert cells[_Y_NOW] == "5.00%"


def test_dashboard_uses_dividend_value(client, db):
    seed_settings(db)
    _seed_holding_with_dividends(db, dividend=40)
    body = client.get("/").text
    cells = _row_num_cells(body, "テスト銘柄")
    assert cells[_Y_BUY] == "5.00%"
    assert cells[_Y_NOW] == "4.00%"
    assert cells[_DIV_AMT] == "4,000"
    assert cells[_YB_NOW] == "9.00%"
    assert _kpi_value(body, "年間配当予想（税引き前）") == "¥4,000"


@pytest.mark.parametrize("dividend_row", [True, False])
def test_dashboard_no_dividend_is_zero(client, db, dividend_row):
    seed_settings(db)
    # 配当なし／マスタ行のみ（Issue #586）: 配当利回りは空欄で
    # 平均から除外し、年間配当予想額は 0。優待込みは優待体感額
    # だけが残る (5000 / (1000×100) = 5.00%)。
    _seed_holding_with_dividends(
        db, dividend=None, dividend_row=dividend_row)
    body = client.get("/").text
    cells = _row_num_cells(body, "テスト銘柄")
    assert cells[_Y_BUY] == "―"
    assert cells[_Y_NOW] == "―"
    assert cells[_DIV_AMT] == "0"
    assert cells[_YB_NOW] == "5.00%"
    assert _kpi_value(body, "年間配当予想（税引き前）") == "¥0"


# --- B. マスタ: 優待込み利回りの前提株数 ---------------------------

def _master_row(code="9999", dividend_forecast=140,
                benefit_value=3000, cur_price=2780):
    return {
        "code": code,
        "dividend_forecast": dividend_forecast,
        "benefit_value": benefit_value,
        "cur_price": cur_price,
    }


def test_master_yield_benefit_assumes_100_shares():
    from app.routes.pages.master import _with_yields

    # 保有情報（total_shares）が無い行は100株前提（Issue #586）。
    r = _with_yields(_master_row())
    # 利回り（現在値）は不変: 140 / 2780
    assert r["yield_now"] == pytest.approx(140 / 2780)
    # 優待込み: (140×100 + 3000) / (2780×100) ≒ 6.115%
    assert r["yield_benefit"] == pytest.approx((140 * 100 + 3000) / (2780 * 100))
    # 保有合計株数がある行はその株数を前提にする。
    r = _with_yields(dict(_master_row(), total_shares=300))
    assert r["yield_benefit"] == pytest.approx(
        (140 * 300 + 3000) / (2780 * 300))


def test_master_yield_benefit_uses_dividend():
    from app.routes.pages.master import _with_yields

    r = _with_yields(_master_row(dividend_forecast=140))
    assert r["yield_now"] == pytest.approx(140 / 2780)
    assert r["yield_benefit"] == pytest.approx((140 * 100 + 3000) / (2780 * 100))


def test_master_yields_none_without_price():
    from app.routes.pages.master import _with_yields

    r = _with_yields(_master_row(cur_price=None))
    assert r["yield_now"] is None
    assert r["yield_benefit"] is None


def test_master_page_yield_benefit_uses_total_shares(client, db):
    # 保有100株のため前提株数は100株となり、従来と同じ値になる。
    seed_settings(db)
    _seed_holding_with_dividends(
        db, avg_price=2000, price=2780,
        dividend=140, benefit=3000)
    body = client.get("/master").text
    idx = body.find("テスト銘柄")
    assert idx != -1
    row = body[idx:body.find("</tr>", idx)]
    # 単位なしの <td class="num"> は利回り2列（現在値・優待込み）だけ。
    yields = re.findall(r'<td class="num">([^<]*)</td>', row)
    assert yields == ["5.04%", "6.12%"]
