"""描画の回帰テスト。

文字列ベースの既存テストでは検出できない「実際に描画すると崩れる」
問題を、ブラウザで描画して数値で固定する。過去に実物で見つかった
不具合（日付セルの折り返し、設定スイッチの位置ずれ）の再発防止。
"""

from helpers import single_line_info

EXPECTED_SWITCH_INSET_PX = 16
TOLERANCE_PX = 1


def test_settings_switches_aligned_right(page, app_server):
    """設定画面の2スイッチ（otel／swagger）は、行の右端から同じ距離（16px）にそろう。

    「操作」節と確認ダイアログ設定のスイッチは #295 で廃止され、
    残るスイッチは OpenTelemetry 連携と開発者向けの2つになった。
    どちらも #567 でシステムタブへ移ったため、そちらを開く。"""
    page.goto(app_server + "/settings?tab=system")
    distances = page.locator("input.switch").evaluate_all(
        """(els) => els.map(el => {
          const r = el.getBoundingClientRect();
          const row = el.closest('tr').getBoundingClientRect();
          return {name: el.name, distance: row.right - r.right};
        })"""
    )
    assert len(distances) == 2, distances
    for d in distances:
        assert abs(d["distance"] - EXPECTED_SWITCH_INSET_PX) <= TOLERANCE_PX, (
            f"{d['name']} の右端距離が {d['distance']}px で"
            f" {EXPECTED_SWITCH_INSET_PX}px からずれている"
        )
    values = [d["distance"] for d in distances]
    assert max(values) - min(values) <= TOLERANCE_PX, (
        f"スイッチの右端距離がそろっていない: {distances}"
    )


def test_history_dates_single_line(page, app_server):
    """売買履歴の日付セルは折り返さず1行に収まる。

    現行の購入履歴表は注文日・約定日の2列を持つため、3行×2列＝6件。
    """
    page.goto(app_server + "/orders-and-stock-events")
    cells = single_line_info(page, "#buys tbody td.date")
    assert len(cells) == 6, cells
    for cell in cells:
        assert cell["text"], "日付セルが空（シードの日付が出ていない）"
        assert cell["lines"] == 1, f"日付セルが折り返している: {cell}"


def test_holdings_dates_single_line(page, app_server, db_url):
    """保有銘柄一覧の日付セル（判断日）は折り返さず1行に収まる。

    買付日列は是正で削除されたため、現存する日付列の判断日で固定する。
    シードには判断日が無いので、このテストで判断を入れてから開く。
    """
    import psycopg
    with psycopg.connect(db_url, autocommit=True) as conn:
        for code in ("1111", "2222", "3333"):
            conn.execute(
                "INSERT INTO stock_judgments(code, judgment_on)"
                " VALUES (%s, DATE '2026-04-01')"
                " ON CONFLICT(code) DO UPDATE"
                " SET judgment_on = EXCLUDED.judgment_on",
                (code,),
            )
    page.goto(app_server + "/")
    cells = single_line_info(page, "#holdings tbody td.date")
    assert len(cells) == 3, cells
    for cell in cells:
        assert cell["text"], "判断日セルが空（シードの日付が出ていない）"
        assert cell["lines"] == 1, f"判断日セルが折り返している: {cell}"
