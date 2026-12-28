"""銘柄名リンクの全画面統一（Issue #788、ろじさん決定）。

統一の仕様: 銘柄名が出る画面すべてで、銘柄名は別タブで銘柄詳細
（/stocks/<コード>）へリンクする。描き方は _macros.html の
name_link マクロに一本化し、画面ごとに形を作らない。

リンクにしない場所（切り分け）:
- 銘柄詳細画面自身の見出し（stock_detail.html）
- 入力欄の中・コード入力時の解決プレビュー（.preview-name）・
  編集ダイアログの題名（JS のテキスト）
- 投資信託のファンド名（銘柄詳細を持たない）
"""
import re
from pathlib import Path

from conftest import seed_stock_holding

ROOT = Path(__file__).resolve().parent.parent
TEMPLATES = ROOT / "web" / "app" / "templates"

LINK = '<a href="/stocks/{code}" target="_blank" rel="noopener">'


def test_name_span_only_in_macro_and_fund_name():
    """銘柄名の .name span 直書きはマクロ内だけに残す。

    投資信託のファンド名（investment_trusts_rows.html）は銘柄詳細を
    持たないため対象外として残る。
    """
    offenders = {}
    for path in sorted(TEMPLATES.glob("*.html")):
        if path.name in ("_macros.html", "investment_trusts_rows.html"):
            continue
        hits = path.read_text(encoding="utf-8").count(
            '<span class="name">')
        if hits:
            offenders[path.name] = hits
    assert offenders == {}, offenders


def test_no_stock_name_link_to_other_screens():
    """銘柄名リンクの宛先は銘柄詳細だけ（一覧画面へ寄せない）。"""
    for path in sorted(TEMPLATES.glob("*.html")):
        text = path.read_text(encoding="utf-8")
        assert not re.search(
            r'href="/(candidates|benefit-memos)"><span class="name">',
            text), path.name


def test_design_and_catalog_state_unified_spec():
    design = (ROOT / "DESIGN.md").read_text(encoding="utf-8")
    assert "銘柄名が出る画面すべて" in design
    assert "name_link" in design
    catalog = (TEMPLATES / "component_catalog.html").read_text(
        encoding="utf-8")
    assert "銘柄名が出る画面すべて" in catalog
    assert "name_link" in catalog


def test_master_and_benefit_memos_name_links(client, db):
    seed_stock_holding(db, code="1001", name="優待あり銘柄",
                       benefit=5000)
    db.commit()
    for url in ("/master", "/benefit-memos"):
        page = client.get(url).text
        assert LINK.format(code="1001") in page, url
        assert '<span class="name">優待あり銘柄</span>' in page, url
        # 銘柄コードの外部リンクは残る。
        assert "https://finance.yahoo.co.jp/quote/1001" in page, url
