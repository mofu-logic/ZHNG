"""Issue #74: 銘柄詳細「株価推移」の操作スモーク。

現在値の次にグラフが出て、期間タブの切り替えで対象期間と統計が
サーバ側の計算結果に差し替わること、保有銘柄では平均取得単価の
凡例が出ること、「？」に句点改行の説明が出ることを実ブラウザで
確認する。
"""
import sys
from datetime import date, timedelta
from pathlib import Path

import psycopg
from playwright.sync_api import expect
from psycopg.rows import dict_row

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "web"))


def _seed_price_history(db_url):
    from app.jquants_daily_bars import ensure_daily_bars_schema

    today = date.today()
    with psycopg.connect(db_url, row_factory=dict_row) as conn:
        ensure_daily_bars_schema(conn)
        conn.execute(
            "DELETE FROM jquants_daily_bars WHERE stock_code = '1111'")
        # 蓄積日足：約2年前の分（全期間でだけ見える）
        old_day = today - timedelta(days=730)
        conn.execute(
            "INSERT INTO jquants_daily_bars(bar_date, code, stock_code,"
            " close, volume, adj_factor) VALUES (%s, '11110', '1111',"
            " 500, 10000, 1)", (old_day,))
        # 相場表由来：直近400日の平日分
        conn.execute(
            "DELETE FROM daily_snapshots WHERE code = '1111'")
        day = today - timedelta(days=400)
        close = 800.0
        while day <= today:
            if day.weekday() < 5:
                close += 1.0
                conn.execute(
                    "INSERT INTO daily_snapshots(code, snap_date,"
                    " close_price, volume) VALUES ('1111', %s, %s, %s)",
                    (day, close, 100000))
            day += timedelta(days=1)
        # 平均取得単価が途中で変わる保有イベント
        conn.execute(
            "INSERT INTO holding_events(code, account_type, broker,"
            " kind, source_type, event_date, abs_shares,"
            " abs_avg_price) VALUES ('1111', '特定', 'テスト証券',"
            " 'baseline', 'manual', %s, 100, 800)",
            (today - timedelta(days=300),))
        conn.execute(
            "INSERT INTO holding_events(code, account_type, broker,"
            " kind, source_type, event_date, delta_shares, price)"
            " VALUES ('1111', '特定', 'テスト証券', 'buy', 'buy_lot',"
            " %s, 100, 1000)", (today - timedelta(days=100),))
        conn.commit()
    return old_day


def test_price_history_chart_and_period_tabs(page, app_server, db_url):
    old_day = _seed_price_history(db_url)
    page.goto(f"{app_server}/stocks/1111")
    section = page.locator("#stock-price-history-section")
    expect(section).to_be_visible()
    # 初期表示は1年で、グラフが描画される
    expect(section.locator(".tab.active")).to_have_text("1年")
    canvas = section.locator("#price-history-chart")
    box = canvas.bounding_box()
    assert box and box["width"] > 100 and box["height"] > 100
    stats = section.locator("#price-history-stats")
    expect(stats).to_contain_text("期間高値")
    expect(stats).to_contain_text("騰落率")
    range_1y = section.locator("#price-stat-range").inner_text()
    assert old_day.isoformat() not in range_1y
    # 終値（上段）と出来高（下段）が段組みで分かれている
    panes = page.evaluate(
        """() => {
          const chart = Chart.getChart('price-history-chart');
          return {
            labels: chart.data.datasets.map(d => d.label),
            priceBottom: chart.scales.y.bottom,
            volumeTop: chart.scales.y1.top,
            points: chart.data.labels.length,
          };
        }""")
    assert panes["labels"] == ["終値", "平均取得単価", "出来高"]
    assert panes["volumeTop"] >= panes["priceBottom"] - 1
    assert panes["points"] > 200
    # 保有銘柄では平均取得単価の凡例が出る
    expect(section.locator("#price-history-line-legend")
           ).to_contain_text("平均取得単価")
    # 全期間へ切り替えると対象期間が蓄積日足の分まで広がる
    section.locator(".tab[data-period='all']").click()
    expect(section.locator(".tab.active")).to_have_text("全期間")
    expect(section.locator("#price-stat-range")).to_contain_text(
        old_day.isoformat())
    # 1か月へ切り替えると対象期間が狭まる
    section.locator(".tab[data-period='1m']").click()
    expect(section.locator(".tab.active")).to_have_text("1か月")
    expect(section.locator("#price-stat-range")).not_to_contain_text(
        old_day.isoformat())
    box = canvas.bounding_box()
    assert box and box["width"] > 100 and box["height"] > 100
    # 「？」を開くと句点改行の説明が出て、出典依存の文言は無い
    page.locator(
        "#stock-price-history-section").locator(
        "xpath=preceding-sibling::div[contains(@class,'pagehead')][1]"
        "//span[contains(@class,'help')]").hover()
    popover = page.locator("#tooltip-popover")
    expect(popover).to_be_visible()
    text = popover.inner_text()
    assert "データがない日" in text
    assert "\n" in text
    assert "J-Quants" not in page.locator("body").inner_text()
