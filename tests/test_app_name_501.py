"""アプリ表示名「FIRE資産管理」とタブタイトル統一（Issue #501）。

- 表示名は「株式ポートフォリオ」から「FIRE資産管理」へ。
  ヘッダー・タブタイトル・API名・READMEが対象で、旧名の固定文言を
  残さない（二重の出所を作らない）。
- タブタイトルは全画面「FIRE資産管理 - 画面名」。画面名は
  メニュー表示名とそろえる。銘柄詳細は銘柄が分かる形を保つ。
"""
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

PAGES = {
    "/summary": "サマリー",
    "/stocks/holdings": "銘柄一覧",
    "/stocks/benefits": "銘柄一覧",
    "/stocks/all": "銘柄一覧",
    "/orders-and-stock-events": "注文と株式イベント",
    "/benefit-memos": "優待メモ",
    "/stocks/candidates": "銘柄一覧",
    "/ai-screening": "AIスクリーニング",
    "/assets": "資産と収入",
    "/expenses": "費用と税金",
    "/settings": "設定",
    "/data": "データ更新",
    "/logs": "ログ",
    "/component-catalog": "部品見本",
}


def _title(html):
    m = re.search(r"<title>(.*?)</title>", html, re.S)
    assert m, html[:200]
    return m.group(1).strip()


def test_tab_titles_are_app_name_and_screen_name(client, db):
    for url, screen in PAGES.items():
        html = client.get(url).text
        assert _title(html) == f"FIRE資産管理 - {screen}", url
        assert '<div class="logo">FIRE資産管理</div>' in html, url


def test_stock_detail_title_keeps_stock_identity(client, db):
    from conftest import seed_stock_holding
    seed_stock_holding(db, code="9999", name="テスト銘柄")
    db.commit()
    html = client.get("/stocks/9999").text
    assert _title(html) == "FIRE資産管理 - 銘柄詳細：テスト銘柄（9999）"


def test_old_app_name_not_left_in_display_surfaces():
    targets = [ROOT / "README.md", ROOT / "web" / "app" / "main.py"]
    targets += sorted((ROOT / "web" / "app" / "templates").glob("*.html"))
    offenders = [str(p.relative_to(ROOT)) for p in targets
                 if "株式ポートフォリオ" in p.read_text(encoding="utf-8")
                 or "株式ポートフェリオ" in p.read_text(encoding="utf-8")]
    assert offenders == [], offenders
    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    assert readme.startswith("# ZHNG（FIRE資産管理）")
