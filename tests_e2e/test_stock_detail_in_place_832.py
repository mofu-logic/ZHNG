"""Issue #832: 銘柄詳細の訂正・実績合わせで再読み込みしないこと。

保有の状態・判断・配当優待・履歴・操作の各節をその場で差し替え、
差し替え後も判断の即時保存と操作が効くことを固定する。
"""
import psycopg
from playwright.sync_api import expect

from helpers import dialog_ok


def _seed_baseline(db_url):
    with psycopg.connect(db_url) as conn:
        conn.execute(
            "UPDATE holdings SET broker='テスト証券'"
            " WHERE code='1111'")
        conn.execute(
            "INSERT INTO holding_events(code, account_type, broker,"
            " kind, source_type, event_date, abs_shares,"
            " abs_avg_price, not_in_baseline)"
            " VALUES ('1111', '特定', 'テスト証券', 'baseline',"
            " 'manual', DATE '2026-01-10', 100, 800, false)")
        conn.commit()


def test_align_and_correction_in_place(page, app_server, db_url):
    _seed_baseline(db_url)
    page.goto(f"{app_server}/stocks/1111")
    navs = []
    page.on("framenavigated",
            lambda f: navs.append(f.url)
            if f == page.main_frame else None)

    # 実績に合わせる: 株数と優待がその場で追随する
    page.locator("#stock-adjustments input[name='shares']").fill("120")
    page.locator("#stock-adjustments select[name='benefit_status']") \
        .select_option("なし")
    page.get_by_role("button", name="合わせる").click()
    expect(page.locator("#stock-holdings tbody tr").first) \
        .to_contain_text("120")
    expect(page.locator("#benefit-status")).to_have_value("なし")
    expect(page.locator(
        "#stock-adjustments input[name='shares']")).to_have_value("120")
    assert navs == [], navs

    # 節差し替え後も判断の即時保存が効く
    page.locator("#judgment-note").fill("その場更新の確認")
    page.locator("#judgment-note").blur()
    expect(page.locator("#judgment-on")).not_to_have_text("―")
    assert navs == [], navs

    # 保有状態の訂正: プレビュー→適用で保有と履歴がその場で変わる
    page.locator("#stock-corrections input[name='shares']").fill("130")
    page.get_by_role("button", name="訂正する").click()
    expect(page.locator("#correction-preview")).to_be_visible()
    page.get_by_role("button", name="訂正する").click()
    dialog_ok(page).click()
    expect(page.locator("#stock-holdings tbody tr").first) \
        .to_contain_text("130")
    expect(page.locator("#stock-events")).to_contain_text("保有状態の訂正")
    assert navs == [], navs
