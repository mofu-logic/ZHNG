"""Issue #788 束2・束3: 部品見本に新しい型の節が出る（操作スモーク）。"""
from playwright.sync_api import expect

ITEMS = [
    "項目・値表", "分類節と項目行", "即時保存フォーム", "主アクション行",
    "行操作セル", "選択肢グループ", "実行操作行",
    "グラフ", "AI回答本文", "生テキスト表示", "状態・符号表示",
]


def test_catalog_shows_bundle23_sections(page, app_server):
    page.goto(app_server + "/component-catalog")
    for item in ITEMS:
        expect(page.locator("h2", has_text=item).first).to_be_visible()
    # 状態表示とインラインエラーの切り分けが読める。
    expect(page.locator("body")).to_contain_text(
        "状態表示とインラインエラーは分ける")
