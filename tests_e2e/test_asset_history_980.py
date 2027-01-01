"""Issue #980: サマリー「資産の推移」の操作スモーク。

保有銘柄の業種別比率の上に積み上げ面グラフが出て、初期期間は
3か月、期間タブの切り替えで対象期間が差し替わり、選んだ期間が
Cookie に保存されて再読み込み後も復元されること、凡例が
株式／投資信託／合計取得額／◆だけであることを実ブラウザで
確認する。
"""
from datetime import date, timedelta

import psycopg
from playwright.sync_api import expect
from psycopg.rows import dict_row


def _seed(db_url):
    today = date.today()
    with psycopg.connect(db_url, row_factory=dict_row) as conn:
        conn.execute(
            "DELETE FROM daily_snapshots WHERE code = '1111'")
        conn.execute(
            "DELETE FROM holding_events WHERE code = '1111'")
        conn.execute("DELETE FROM holdings WHERE code = '1111'")
        conn.execute(
            "INSERT INTO holdings(code, account_type, broker,"
            " avg_price, shares) VALUES ('1111', '特定',"
            " 'テスト証券', 950, 200)"
            " ON CONFLICT DO NOTHING")
        conn.execute(
            "INSERT INTO holding_events(code, account_type, broker,"
            " kind, source_type, event_date, abs_shares,"
            " abs_avg_price) VALUES ('1111', '特定', 'テスト証券',"
            " 'baseline', 'manual', %s, 100, 900)",
            (today - timedelta(days=200),))
        conn.execute(
            "INSERT INTO holding_events(code, account_type, broker,"
            " kind, source_type, event_date, delta_shares, price)"
            " VALUES ('1111', '特定', 'テスト証券', 'buy', 'buy_lot',"
            " %s, 100, 1000)", (today - timedelta(days=10),))
        day = today - timedelta(days=200)
        close = 800.0
        while day <= today:
            if day.weekday() < 5:
                close += 1.0
                conn.execute(
                    "INSERT INTO daily_snapshots(code, snap_date,"
                    " close_price, volume) VALUES ('1111', %s, %s, %s)",
                    (day, close, 100000))
            day += timedelta(days=1)
        conn.execute(
            "DELETE FROM investment_trust_daily_records")
        for offset, value in ((40, 50000), (10, 55000), (0, 56000)):
            conn.execute(
                "INSERT INTO investment_trust_daily_records("
                "record_date, evaluation_amount_yen,"
                " acquisition_amount_yen) VALUES (%s, %s, %s)",
                (today - timedelta(days=offset), value,
                 45000 if offset else 50000))
        conn.commit()
    return today


def test_asset_history_chart_tabs_and_cookie(page, app_server, db_url):
    today = _seed(db_url)
    page.goto(f"{app_server}/summary")
    section = page.locator("#asset-history-section")
    expect(section).to_be_visible()
    # 初期期間は3か月で、グラフが描画される
    expect(section.locator(".tab.active")).to_have_text("3か月")
    canvas = section.locator("#asset-history-chart")
    box = canvas.bounding_box()
    assert box and box["width"] > 100 and box["height"] > 100
    # 凡例は株式／投資信託／合計取得額／◆だけ
    legend = section.locator(".asset-history-legend").inner_text()
    for label in ("株式", "投資信託", "合計取得額", "◆"):
        assert label in legend
    assert "上端" not in legend
    # 積み上げ系列と破線・マーカーの配線
    chart_info = page.evaluate(
        """() => {
          const chart = Chart.getChart('asset-history-chart');
          return {
            labels: chart.data.datasets.map(d => d.label),
            stacks: chart.data.datasets.map(d => d.stack),
            markers: chart.data.datasets[3].data
              .filter(v => v !== null).length,
            points: chart.data.labels.length,
          };
        }""")
    assert chart_info["labels"] == ["株式", "投資信託", "合計取得額", "◆"]
    assert chart_info["stacks"][:2] == ["total", "total"]
    assert chart_info["markers"] >= 1
    range_3m = section.locator("#asset-stat-range").inner_text()
    assert (today - timedelta(days=200)).isoformat() not in range_3m
    # 全期間へ切り替えると対象期間が広がり、Cookie に保存される
    section.locator(".tab[data-period='all']").click()
    expect(section.locator(".tab.active")).to_have_text("全期間")
    expect(section.locator("#asset-stat-range")).to_contain_text(
        (today - timedelta(days=40)).isoformat())
    cookies = {c["name"]: c["value"]
               for c in page.context.cookies()}
    assert cookies.get("period_asset-history") == "all"
    # 再読み込みしても選んだ期間が復元される
    page.reload()
    section = page.locator("#asset-history-section")
    expect(section.locator(".tab.active")).to_have_text("全期間")
    # 1か月へ切り替えると対象期間が狭まる
    section.locator(".tab[data-period='1m']").click()
    expect(section.locator(".tab.active")).to_have_text("1か月")
    expect(section.locator("#asset-stat-range")).not_to_contain_text(
        (today - timedelta(days=40)).isoformat())
    box = section.locator("#asset-history-chart").bounding_box()
    assert box and box["width"] > 100 and box["height"] > 100
    # 「？」を開くと句点改行の説明が出る
    page.locator("#asset-history-section").locator(
        "xpath=preceding-sibling::div[contains(@class,'pagehead')][1]"
        "//span[contains(@class,'help')]").hover()
    popover = page.locator("#tooltip-popover")
    expect(popover).to_be_visible()
    text = popover.inner_text()
    assert "投資信託は日次記録を始めた日以降だけ表示されます" in text
    assert "\n" in text


def test_single_fund_record_band_is_visible(page, app_server, db_url):
    # Issue #996: 投資信託の記録が最終日の1日分だけでも、緑の
    # 縦の帯が株式の上端から合計まで描かれ、点が右端で切れない。
    today = _seed(db_url)
    with psycopg.connect(db_url, row_factory=dict_row) as conn:
        conn.execute("DELETE FROM investment_trust_daily_records")
        conn.execute(
            "INSERT INTO investment_trust_daily_records("
            "record_date, evaluation_amount_yen,"
            " acquisition_amount_yen) VALUES (%s, %s, %s)",
            (today, 100000, 90000))
        conn.commit()
    page.goto(f"{app_server}/summary")
    section = page.locator("#asset-history-section")
    expect(section).to_be_visible()
    page.wait_for_timeout(1300)
    result = page.evaluate(
        """() => {
          const chart = Chart.getChart('asset-history-chart');
          const fund = chart.getDatasetMeta(1).data.at(-1);
          const stock = chart.getDatasetMeta(0).data.at(-1);
          const canvas = chart.canvas;
          const scale = canvas.width / canvas.clientWidth;
          const ctx = canvas.getContext('2d');
          const x0 = Math.round((fund.x - 5) * scale);
          const y0 = Math.round((fund.y + 12) * scale);
          const w = Math.round(10 * scale);
          const h = Math.round((stock.y - fund.y - 24) * scale);
          const pixels = ctx.getImageData(x0, y0, w, h).data;
          let green = 0;
          for (let i = 0; i < pixels.length; i += 4) {
            if (pixels[i + 1] > pixels[i] + 20
                && pixels[i + 1] > pixels[i + 2] + 20) { green++; }
          }
          return {green, fundX: fund.x, right: chart.chartArea.right,
                  canvasW: canvas.clientWidth,
                  fundY: fund.y, stockY: stock.y};
        }""")
    assert result["stockY"] - result["fundY"] > 40
    assert result["green"] > 100
    # 点（半径6）がキャンバス右端で切れない
    assert result["fundX"] + 6 <= result["canvasW"]
