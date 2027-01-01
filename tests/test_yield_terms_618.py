"""Issue #618: 利回りの表示用語を一般的な呼称に合わせる。

仕様（2026-12-21、ろじさん決定）:
- 「利回り（買値）」→「取得利回り」
- 「利回り（現在値）」→「配当利回り」
- 「優待込み（現在値）」→「優待込み利回り」
- KPIの表示も「平均取得利回り」「平均配当利回り」「配当利回り」に
  合わせる（設定画面の目標ラベルもKPIの呼称に追随する）。
- DESIGN.md第12節の呼称登録も追随させる。

銘柄詳細の「配当利回り（現在値）」「優待込み利回り（現在値）」も
同じ概念の表示なので、それぞれ「配当利回り」「優待込み利回り」とする。
説明文・「？」ツールチップの文面は対象外。
"""
import re
from pathlib import Path

from conftest import seed_settings, seed_stock_holding

OLD_TERMS = [
    "利回り（買値）",
    "利回り（現在値）",
    "優待込み（現在値）",
    "配当利回り（現在値）",
    "優待込み利回り（現在値）",
    "平均配当利回り（買値ベース）",
    "平均配当利回り（現在値ベース）",
    "配当利回り（評価額ベース）",
]


def _assert_no_old_terms(page):
    for term in OLD_TERMS:
        assert term not in page, f"旧用語が残っています: {term}"


def test_dashboard_yield_headers_and_kpi_labels(client, db):
    seed_settings(db)
    seed_stock_holding(db)
    page = client.get("/").text
    # 保有銘柄一覧の見出し
    assert 'data-sort="y_buy"' in page
    assert 'data-column-label="取得利回り"' in page
    assert 'data-sort="y_now"' in page
    assert 'data-column-label="配当利回り"' in page
    assert 'data-sort="yb_now"' in page
    assert 'data-column-label="優待込み利回り"' in page
    # 利回りフィルタは種別ごとの2行1枠（#788）
    assert "<span>優待込み利回り（%）</span>" in page
    # KPIラベル（並び順も含めて固定する。表示先はサマリー最上段 #1021）
    labels = re.findall(r'<div class="k">([^<]+)',
                        client.get("/summary").text)
    assert labels == [
        "保有株 評価額合計",
        "投資信託 評価額合計",
        "損益合計額",
        "保有株 損益額",
        "保有株 損益率",
        "投資信託 損益額",
        "投資信託 損益率",
        "年間配当予想（税引き前）",
        "月あたり配当（税引き後）",
        "年間分配金予想",
        "月あたり分配金",
        "年間収入予想",
        "月あたり収入予想",
        "保有株 配当利回り",
        "平均配当利回り",
        "平均取得利回り",
    ], labels
    _assert_no_old_terms(page)


def test_master_yield_headers(client, db):
    seed_settings(db)
    seed_stock_holding(db)
    page = client.get("/").text
    assert 'data-column-label="配当利回り"' in page
    assert 'data-column-label="優待込み利回り"' in page
    _assert_no_old_terms(page)


def test_stock_detail_yield_labels(client, db):
    seed_settings(db)
    seed_stock_holding(db)
    page = client.get("/stocks/9999").text
    assert "<th>配当利回り</th>" in page
    assert "<th>優待込み利回り</th>" in page
    _assert_no_old_terms(page)


def test_settings_yield_target_labels(client, db):
    seed_settings(db)
    page = client.get("/settings").text
    assert "目標：平均取得利回り（%）" in page
    assert "目標：平均配当利回り（%）" in page
    assert "目標：保有株 配当利回り（%）" in page
    # 保存時の項目名表示（FIELD_LABELS）も同じ呼称に揃える
    assert "target_yield_buy_pct: '目標：平均取得利回り'" in page
    assert "target_yield_now_pct: '目標：平均配当利回り'" in page
    assert "target_yield_portfolio_pct: '目標：保有株 配当利回り'" in page
    _assert_no_old_terms(page)


def test_design_md_registers_new_yield_terms():
    design = (Path(__file__).resolve().parent.parent / "DESIGN.md") \
        .read_text(encoding="utf-8")
    section = design.split("## 12.", 1)[1].split("\n## ", 1)[0]
    for term in ("取得利回り", "配当利回り", "優待込み利回り",
                 "平均取得利回り", "平均配当利回り"):
        assert term in section, f"DESIGN.md第12節に未登録: {term}"
    _assert_no_old_terms(section)
