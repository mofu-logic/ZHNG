"""Issue #295 決定34・35・38: データ更新画面とログ画面の是正（E2E）。

実ブラウザで確認する:
1. /data「最新の取得値」に1株配当・配当利回りの列が見え、値が
   直近スナップショットの取得値で表示されること。配当利回りの
   見出しクリックで実際に行が並び替わること（昇順→降順）。
2. /logs に ID 列が見えること、ERROR と WARNING の文字色が異なる
   系統（赤／amber）であること、詳細にホバーすると全文の
   ツールチップ（共有 popover #tooltip-popover）が出ること。

シードは tests_e2e/conftest.py の最小シード（1111 テスト電気・
2222 サンプル食品・3333 モデル銀行。現在値 1000／1600／2100）に、
本ファイルでスナップショットとログを足す。日付は固定日で、
実時刻には依存しない。
"""
import time

import psycopg
from playwright.sync_api import expect

LATEST_TABLE = (
    "xpath=//h2[normalize-space()='データ取得結果']/following::table[1]"
)

# CSS 変数の実色（web/app/static の --color-negative / --color-attention）。
RED_RGB = "rgb(198, 47, 59)"
AMBER_RGB = "rgb(217, 154, 43)"

LONG_DETAIL = "detail=abcdefghijklmnopqrstuvwxyz0123456789-long"


def _seed_snapshots(db_url):
    with psycopg.connect(db_url) as conn:
        conn.execute(
            "INSERT INTO daily_snapshots(code, snap_date, close_price,"
            " dividend_forecast, dividend_yield) VALUES"
            " ('1111', CURRENT_DATE, 1000, 40, 4.00),"
            " ('2222', CURRENT_DATE, 1600, 30, 1.88),"
            " ('3333', CURRENT_DATE, 2100, 105, 5.00)"
            " ON CONFLICT (code, snap_date) DO NOTHING"
        )
        conn.commit()


def _seed_logs(db_url):
    with psycopg.connect(db_url) as conn:
        conn.execute(
            "INSERT INTO app_logs(ts, severity, severity_number, body,"
            " attributes) VALUES"
            " (now(), 'ERROR', 17, 'e295.error_event', '{}'::jsonb),"
            " (now(), 'WARNING', 13, 'e295.warning_event', %s::jsonb)",
            ('{"detail": "abcdefghijklmnopqrstuvwxyz0123456789-long"}',),
        )
        conn.commit()


def _codes(page):
    cells = page.locator(LATEST_TABLE).locator("tbody td.code")
    return [
        cells.nth(i).inner_text().split()[0] for i in range(cells.count())
    ]


def _expect_codes(page, expected, timeout=5.0):
    deadline = time.monotonic() + timeout
    actual = []
    while True:
        actual = _codes(page)
        if actual == expected:
            return
        if time.monotonic() >= deadline:
            break
        time.sleep(0.1)
    assert actual == expected, f"行順: 期待={expected} 実際={actual}"


def _level_color(page, body):
    row = page.locator("#logs-tbody tr", has_text=body)
    # 列順: ID／日時／レベル／イベント／詳細。レベルは3番目のセル。
    return row.locator("td").nth(2).evaluate(
        "el => getComputedStyle(el).color"
    )


# ------------------------------------------------------------ データ更新

def test_data_results_table_shows_status_columns(
        page, app_server, db_url):
    _seed_snapshots(db_url)
    page.goto(app_server + "/data")
    table = page.locator(LATEST_TABLE)
    for label in ("項目", "状態", "最新データ", "最終成功",
                  "件数・内容", "次回予定"):
        expect(table.locator(
            "thead th", has_text=label)).to_have_count(1)
    expect(table.locator("tbody tr").first).to_be_visible()


def test_data_results_table_has_no_old_sections(
        page, app_server, db_url):
    _seed_snapshots(db_url)
    page.goto(app_server + "/data")
    # 旧節（#640 で廃止）は出ない。
    expect(page.locator("h2", has_text="最新の取得値")).to_have_count(0)
    expect(page.locator("h2", has_text="データ取得結果")).to_have_count(1)


# ---------------------------------------------------------------- ログ

def test_logs_id_column_and_level_colors(page, app_server, db_url):
    _seed_logs(db_url)
    page.goto(app_server + "/logs")
    heads = page.locator("table thead th")
    expect(heads.nth(0)).to_have_text("ID")
    # ID 列に app_logs の id（数字）が出ていること。
    row = page.locator("#logs-tbody tr", has_text="e295.error_event")
    first_cell = row.locator("td").nth(0).inner_text().strip()
    assert first_cell.isdigit(), f"先頭セルが id ではありません: {first_cell!r}"

    error_color = _level_color(page, "e295.error_event")
    warning_color = _level_color(page, "e295.warning_event")
    assert error_color == RED_RGB, error_color
    assert warning_color == AMBER_RGB, warning_color
    assert error_color != warning_color


def test_logs_detail_hover_shows_full_text(page, app_server, db_url):
    _seed_logs(db_url)
    page.goto(app_server + "/logs")
    row = page.locator("#logs-tbody tr", has_text="e295.warning_event")
    tip = row.locator(".memo-tip")
    expect(tip).to_have_count(1)
    tip.hover()
    box = page.locator("#tooltip-popover")
    expect(box).to_be_visible()
    expect(box).to_contain_text(LONG_DETAIL)
