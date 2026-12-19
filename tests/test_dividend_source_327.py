"""Issue #327: 配当の出所の統一と優待込み利回りの定義。

A. 保有銘柄一覧（ダッシュボード）は全画面で dividend_auto 優先
   （無ければ dividend_forecast）とする。利回り（買値／現在値）、
   優待込み利回り、年間配当予想額、KPI（年間配当予想・平均利回り・
   評価額ベース利回りなど配当から導く値すべて）が auto の値で
   計算されること。auto が NULL なら forecast にフォールバックし、
   両方 NULL／配当行なしの場合は従来どおり 0 として扱うこと。

B. 配当・優待マスタの優待込み利回りは、優待体感額を「その銘柄の
   優待で受け取る総額」とし、保有がない前提で単元100株の保有を
   仮定して (配当×100 ＋ 優待体感額) ÷ (現在値×100) とすること。
   配当は auto 優先で解決した値を使う。価格が無い銘柄は両利回り
   とも None（表示「―」）。利回り（現在値）＝配当÷現在値は不変。
"""
import re

import pytest

from conftest import seed_settings


def _seed_holding_with_dividends(
    conn,
    code="9999",
    name="テスト銘柄",
    avg_price=800,
    shares=100,
    price=1000,
    dividend_forecast=40,
    dividend_auto=50,
    benefit=5000,
    dividend_row=True,
):
    """forecast と auto に異なる値を入れられるシード。

    conftest.seed_stock_holding は両列に同じ値を書くため、#327 の
    「異なる値で auto が勝つ」ケースはここで用意する。
    """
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
    if dividend_row:
        conn.execute(
            "INSERT INTO dividend_benefits(code, dividend_forecast,"
            " dividend_auto) VALUES (%s, %s, %s)",
            (code, dividend_forecast, dividend_auto),
        )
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


# --- A. ダッシュボード: auto 優先 -----------------------------------


def test_dashboard_uses_dividend_auto_over_forecast(client, db):
    seed_settings(db)
    # avg 800 / price 1000 / shares 100 / benefit 5000
    # forecast 40 なら 買値5.00%・現在値4.00%・配当4,000・優待込み9.00%
    # auto 50 なら 買値6.25%・現在値5.00%・配当5,000・優待込み10.00%
    _seed_holding_with_dividends(db, dividend_forecast=40, dividend_auto=50)
    body = client.get("/").text
    cells = _row_num_cells(body, "テスト銘柄")
    assert cells[_Y_BUY] == "6.25%"
    assert cells[_Y_NOW] == "5.00%"
    assert cells[_DIV_AMT] == "5,000"
    assert cells[_YB_NOW] == "10.00%"


def test_dashboard_kpi_uses_dividend_auto_over_forecast(client, db):
    seed_settings(db)
    _seed_holding_with_dividends(db, dividend_forecast=40, dividend_auto=50)
    body = client.get("/").text
    # 年間配当予想 = 50 × 100株、評価額 = 1000 × 100株
    assert _kpi_value(body, "年間配当予想（税引き前）") == "¥5,000"
    assert _kpi_value(body, "平均配当利回り（現在値ベース）") == "5.00%"
    assert _kpi_value(body, "平均配当利回り（買値ベース）") == "6.25%"
    assert _kpi_value(body, "配当利回り（評価額ベース）") == "5.00%"


def test_dashboard_yield_filter_uses_dividend_auto(client, db):
    seed_settings(db)
    # 現在値利回り: forecast では 4.00%、auto では 5.00%。
    # 下限 4.5% のフィルタは auto で計算すれば通る。
    _seed_holding_with_dividends(db, dividend_forecast=40, dividend_auto=50)
    body = client.get(
        "/holdings/rows?yield_type=ynow&yield_min=4.5").text
    assert "テスト銘柄" in body
    cells = _row_num_cells(body, "テスト銘柄")
    assert cells[_Y_NOW] == "5.00%"


def test_dashboard_falls_back_to_forecast_when_auto_is_null(client, db):
    seed_settings(db)
    _seed_holding_with_dividends(db, dividend_forecast=40, dividend_auto=None)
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
    # 両方 NULL／配当行なし: 配当は 0。優待込みは優待体感額だけが残る
    # (5000 / (1000×100) = 5.00%)。
    _seed_holding_with_dividends(
        db, dividend_forecast=None, dividend_auto=None,
        dividend_row=dividend_row)
    body = client.get("/").text
    cells = _row_num_cells(body, "テスト銘柄")
    assert cells[_Y_BUY] == "0.00%"
    assert cells[_Y_NOW] == "0.00%"
    assert cells[_DIV_AMT] == "0"
    assert cells[_YB_NOW] == "5.00%"
    assert _kpi_value(body, "年間配当予想（税引き前）") == "¥0"


# --- B. マスタ: 優待込み利回りは単元100株仮定 -----------------------

def _master_row(code="9999", dividend_auto=140, dividend_forecast=100,
                benefit_value=3000, cur_price=2780):
    return {
        "code": code,
        "dividend_auto": dividend_auto,
        "dividend_forecast": dividend_forecast,
        "benefit_value": benefit_value,
        "cur_price": cur_price,
    }


def test_master_yield_benefit_assumes_100_shares():
    from app.routes.pages.master import _with_yields

    r = _with_yields(_master_row())
    # 利回り（現在値）は不変: 140 / 2780
    assert r["yield_now"] == pytest.approx(140 / 2780)
    # 優待込み: (140×100 + 3000) / (2780×100) ≒ 6.115%
    # 現行式 (140 + 3000) / 2780 ≒ 112.9% が是正対象。
    assert r["yield_benefit"] == pytest.approx((140 * 100 + 3000) / (2780 * 100))


def test_master_yield_benefit_falls_back_to_forecast():
    from app.routes.pages.master import _with_yields

    r = _with_yields(_master_row(dividend_auto=None, dividend_forecast=140))
    assert r["yield_now"] == pytest.approx(140 / 2780)
    assert r["yield_benefit"] == pytest.approx((140 * 100 + 3000) / (2780 * 100))


def test_master_yields_none_without_price():
    from app.routes.pages.master import _with_yields

    r = _with_yields(_master_row(cur_price=None))
    assert r["yield_now"] is None
    assert r["yield_benefit"] is None


def test_master_page_yield_benefit_assumes_100_shares(client, db):
    seed_settings(db)
    _seed_holding_with_dividends(
        db, avg_price=2000, price=2780,
        dividend_forecast=100, dividend_auto=140, benefit=3000)
    body = client.get("/master").text
    idx = body.find("テスト銘柄")
    assert idx != -1
    row = body[idx:body.find("</tr>", idx)]
    # 単位なしの <td class="num"> は利回り2列（現在値・優待込み）だけ。
    yields = re.findall(r'<td class="num">([^<]*)</td>', row)
    assert yields == ["5.04%", "6.12%"]
