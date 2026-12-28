"""Issue #295 是正（見出し階層ほか小修正束ね）のテスト。

仕様の正は Issue #295 の決定（担当指示で渡された変更仕様 1〜11）:

1. 見出し階層（決定41）: ページ見出し h1／節 h2／小節 h3。
   summary・dashboard・orders は隠し h1（.visually-hidden）、
   candidates・master・benefit_memos・holding_events・logs・
   data はページ見出し h2→h1、settings は h2→h1＋節 h3→h2
   （インライン margin-top:22px 除去）、component_catalog は
   h2→h1＋節 h3→h2。app.css は
   `h1, h2, h3 { font-size: 18px; margin: 20px 0 8px; }`、
   `.pagehead h1`、`.visually-hidden` 新設。
2. サマリー Top10 空状態（決定17）: `.section-body` の中に
   `.note` で「値動きのデータはまだありません。」
3. CONFIRM_DIALOGS_ENABLED 削除（決定12）: 設定項目を廃止し
   確認ダイアログは常時有効（enabled: true）。settings テーブルの
   既存行は Alembic マイグレーションで削除する。
4. トークン外の色（決定1）: #7a879c→var(--color-ink-faint)、
   #43506a→var(--color-ink-sub)、#aebdd2→var(--color-border-input)、
   sidebar-toggle の hover は新トークン --color-hover-on-dark。
   DESIGN.md 第2節に hover-on-dark 行を追加。
5. 余白の段外値（決定13）: margin／padding／gap の 4px→6px、
   18px→20px（対象箇所のみ。font-size・幅・高さ等は対象外）。
6. `.sub` 改名（決定2）: 副ボタンは `.subbtn`。
7. インポートのプレースホルダ（決定11）: 列名入力4件は「例：」形式。
8. グラフの区切り色（決定14）: Chart.js の borderColor は
   CSS 変数 --color-surface を getComputedStyle で読む。
9. ラベルのフォールバック（決定24）: 対応表に無い種別・発生源は
   内部名を出さず「不明」。
10. 「廃止」の表示（決定28）: benefit_cell はタグだけを表示。
11. 入力欄の共通ルール（決定5）: 共通入力欄セレクタに
    select・textarea を含める。DESIGN.md 第6節にも明記。

静的照合（テンプレート／CSS／DESIGN.md の実物を読む）が中心で、
描画・API・マイグレーションは DB 依存テストで固定する。
"""
import re
from pathlib import Path

import pytest
from bs4 import BeautifulSoup

from conftest import seed_settings, seed_stock_holding

REPO_ROOT = Path(__file__).resolve().parent.parent
TEMPLATES = REPO_ROOT / "web" / "app" / "templates"
APP_DIR = REPO_ROOT / "web" / "app"
CSS_PATH = APP_DIR / "static" / "app.css"
DESIGN = (REPO_ROOT / "DESIGN.md").read_text(encoding="utf-8")
CSS = CSS_PATH.read_text(encoding="utf-8")
MIGRATIONS_DIR = REPO_ROOT / "web" / "migrations" / "versions"


def _tpl(name):
    return (TEMPLATES / name).read_text(encoding="utf-8")


def _css_rules():
    pairs = []
    for selector, body in re.findall(r"([^{}]+)\{([^}]*)\}", CSS):
        sel = " ".join(selector.split()).replace('"', "")
        pairs.append((sel, body))
    return pairs


def _css_rule(selector):
    for sel, body in _css_rules():
        if sel == selector:
            return " ".join(body.split())
    raise AssertionError(f"app.css にルールがありません: {selector}")


def _root_vars():
    m = re.search(r":root\s*\{([^}]*)\}", CSS)
    assert m, ":root がありません"
    return {
        name: value.strip()
        for name, value in re.findall(r"(--[\w-]+)\s*:\s*([^;]+);", m.group(1))
    }


def _all_app_sources():
    """web/app 配下の .py / .html を {相対パス: 本文} で返す。"""
    out = {}
    for path in sorted(APP_DIR.rglob("*")):
        if path.suffix in (".py", ".html"):
            out[str(path.relative_to(APP_DIR))] = path.read_text(
                encoding="utf-8")
    return out


# ============================================================ 1. 見出し階層

def test_css_heading_rule_covers_h1_h2_h3():
    body = _css_rule("h1, h2, h3")
    assert "font-size: 18px" in body, body
    assert "margin: 20px 0 8px" in body, body


def test_css_pagehead_targets_h1_not_h2():
    body = _css_rule(".pagehead h1")
    assert "margin: 0" in body, body
    selectors = [sel for sel, _ in _css_rules()]
    assert ".pagehead h2" not in selectors


def test_css_defines_visually_hidden():
    body = _css_rule(".visually-hidden")
    assert "display: none" not in body, body
    assert "position: absolute" in body, body
    assert "overflow: hidden" in body or "clip" in body, body


def _hidden_h1(template_name, title):
    text = _tpl(template_name)
    assert re.search(
        r'<h1[^>]*class="[^"]*visually-hidden[^"]*"[^>]*>\s*'
        + re.escape(title) + r"\s*</h1>", text), (
        f"{template_name} に隠し h1「{title}」がありません")


def test_summary_has_hidden_h1():
    _hidden_h1("summary.html", "サマリー")
    # 節の h2 は現状維持（既存の節見出しが h2 のまま並ぶ）。
    # 「バッチ取得結果」節は #635 で削除済み。
    assert "<h2>バッチ取得結果</h2>" not in _tpl("summary.html")
    assert "<h2>値動きの大きかった銘柄 Top10</h2>" in _tpl("summary.html")


def test_dashboard_has_hidden_h1():
    _hidden_h1("dashboard.html", "保有銘柄一覧")


def test_orders_has_hidden_h1():
    _hidden_h1("orders.html", "注文と株式イベント")


@pytest.mark.parametrize("template_name,title", [
    ("candidates.html", "購入候補"),
    ("master.html", "配当・優待マスタ"),
    ("benefit_memos.html", "優待メモ"),
    ("logs.html", "動作ログ"),
])
def test_page_title_promoted_to_h1(template_name, title):
    text = _tpl(template_name)
    assert re.search(r"<h1>\s*" + re.escape(title) + r"\s*</h1>", text), (
        f"{template_name} のページ見出しが h1 になっていません")
    assert not re.search(r"<h2>\s*" + re.escape(title) + r"\s*</h2>", text)


def test_benefit_memos_alert_stays_h2():
    assert "<h2>優待期限アラート</h2>" in _tpl("benefit_memos.html")


def test_data_page_title_h1_inside_pagehead_sections_stay_h2():
    text = _tpl("data.html")
    m = re.search(r'<div class="pagehead">(.*?)</div>', text, re.S)
    assert m and "<h1>データ更新</h1>" in m.group(1), text[:400]
    for section in ("データ取得結果",):
        assert f"<h2>{section}</h2>" in text


def test_settings_headings_promoted_and_inline_margin_removed():
    text = _tpl("settings.html")
    assert re.search(r"<h1>\s*設定\s*</h1>", text)
    assert not re.search(r"<h2>\s*設定\s*</h2>", text)
    assert "<h3" not in text, "settings.html に h3 が残っています"
    assert 'style="margin-top:22px"' not in text
    # 「操作」節は項目3で削除されるため、残る節はすべて h2。
    for section in ("KPI", "優待", "ログ",
                    "OpenTelemetry連携", "開発者向け", "証券会社"):
        assert re.search(r"<h2[^>]*>\s*" + re.escape(section) + r"\s*</h2>",
                         text), f"節「{section}」が h2 になっていません"


def test_component_catalog_headings_promoted():
    # 仕様変更による陳腐化の見直し（2026-12-08、部品見本ページ作り直し
    # e601ac8）: 旧固定は「節は旧 h3 の17件がすべて h2 になり、h3 は
    # 無い」だったが、新仕様では DESIGN.md 第6節の38項目＋カラー／
    # タイポグラフィの全40節を h2 で並べ（Issue #425 で折りたたみ、
    # Issue #745 で行の並び替え操作、Issue #788 でインラインエラーが
    # 増えた）、「見出し」の節（および
    # タイポグラフィ節の18px段階の実物）には見出しの見本として
    # h3 の実物を置く。そのため「h3 が無い」という固定は新仕様と
    # 両立しない。本来の意図は Issue #295 の見出し階層（ページ見出し
    # h1／節 h2／小節 h3 という意味の階層）であり、新仕様の下では
    # 次の形で守る: ページ見出しは h1 が1件、節見出しは h2 が40件、
    # h3 は節の見出しとして濫用されず、見本として置かれた2件だけが
    # .section-body の中にある。
    text = _tpl("component_catalog.html")
    assert re.search(r"<h1>\s*部品見本\s*</h1>", text)
    assert len(re.findall(r"<h1[ >]", text)) == 1, (
        "ページ見出し h1 は1件だけであるべきです")
    assert len(re.findall(r"<h2[ >]", text)) == 40, (
        "節見出しがすべて h2 で40件（目録38項目＋カラー／"
        "タイポグラフィ）になっていません")
    soup = BeautifulSoup(text, "html.parser")
    h3s = soup.find_all("h3")
    assert [h.get_text(strip=True) for h in h3s] == [
        "見出しの見本（h3）", "小節の見本"], (
        "h3 は見出しの見本として置かれた2件だけであるべきです: "
        f"{[h.get_text(strip=True) for h in h3s]}")
    for h in h3s:
        assert h.parent is not None and "section-body" in (
            h.parent.get("class") or []), (
            "見本の h3 は節の中身（.section-body）の中に置かれ、"
            "節見出しとして使われていないべきです")


@pytest.mark.parametrize("path,title", [
    ("/summary", "サマリー"),
    ("/", "保有銘柄一覧"),
    ("/orders-and-stock-events", "注文と株式イベント"),
    ("/candidates", "購入候補"),
    ("/master", "配当・優待マスタ"),
    ("/benefit-memos", "優待メモ"),
    ("/logs", "動作ログ"),
    ("/data", "データ更新"),
    ("/settings", "設定"),
    ("/component-catalog", "部品見本"),
])
def test_rendered_pages_have_single_h1_with_page_title(client, db, path, title):
    seed_settings(db)
    seed_stock_holding(db)
    soup = BeautifulSoup(client.get(path).text, "html.parser")
    h1s = [h.get_text(strip=True) for h in soup.find_all("h1")]
    assert h1s == [title], f"{path} の h1: {h1s}"


# ============================================================ 2. Top10 空状態

def test_summary_top10_empty_state_shape(client, db):
    seed_settings(db)
    seed_stock_holding(db)
    soup = BeautifulSoup(client.get("/summary").text, "html.parser")
    for h in soup.find_all("h2"):
        if h.get_text(strip=True) == "値動きの大きかった銘柄 Top10":
            body = h.find_next_sibling("div", class_="section-body")
            assert body is not None, "Top10 の空状態が .section-body でない"
            notes = [n.get_text(strip=True)
                     for n in body.find_all(class_="note")]
            assert "値動きのデータはまだありません。" in notes, notes
            break
    else:
        raise AssertionError("Top10 の見出しが見つかりません")


def test_summary_top10_empty_state_source_shape():
    text = _tpl("summary.html")
    assert ('<div class="section-body"><div class="note">'
            "値動きのデータはまだありません。</div></div>") in text
    assert 'class="note section-body"' not in text
    assert "データがまだありません。" not in text.replace(
        "値動きのデータはまだありません。", "")


# ============================================ 3. CONFIRM_DIALOGS_ENABLED 削除

def test_no_confirm_dialogs_enabled_anywhere_in_app():
    offenders = [rel for rel, text in _all_app_sources().items()
                 if "confirm_dialogs_enabled" in text
                 or "CONFIRM_DIALOGS_ENABLED" in text]
    assert offenders == [], f"削除対象が残っています: {offenders}"


def test_settings_api_has_no_confirm_dialogs_key(client, db):
    seed_settings(db)
    body = client.get("/api/v1/settings").json()
    assert "confirm_dialogs_enabled" not in body, body.keys()


def test_settings_page_has_no_operation_section(client, db):
    seed_settings(db)
    page = client.get("/settings").text
    assert "確認ダイアログ" not in page
    assert "削除・取消の前に確認ダイアログを表示する" not in page


def test_settings_schemas_have_no_confirm_field():
    schemas = (APP_DIR / "schemas.py").read_text(encoding="utf-8")
    assert "confirm_dialogs_enabled" not in schemas


def test_update_settings_signature_has_no_confirm_arg():
    import inspect

    from app import settings as settings_mod
    assert "confirm_dialogs_enabled" not in inspect.signature(
        settings_mod.update_settings).parameters
    src = Path(settings_mod.__file__).read_text(encoding="utf-8")
    assert "confirm_dialogs_enabled" not in src


@pytest.mark.parametrize("template_name", [
    "dashboard.html", "master.html", "candidates.html", "orders.html",
    "settings.html",
])
def test_confirm_calls_always_enabled(template_name):
    text = _tpl(template_name)
    assert "CONFIRM_DIALOGS_ENABLED" not in text
    assert "BROKER_CONFIRM_DIALOGS_ENABLED" not in text
    # runDeleteFlow を使う画面は enabled: true で常時確認する。
    if "runDeleteFlow" in text:
        assert re.search(r"enabled:\s*true\b", text), (
            f"{template_name} の確認が常時有効（enabled: true）に"
            "なっていません")


def test_migration_deletes_confirm_dialogs_row():
    hits = []
    for path in sorted(MIGRATIONS_DIR.glob("*.py")):
        text = path.read_text(encoding="utf-8")
        if "confirm_dialogs_enabled" in text and re.search(
                r"DELETE\s+FROM\s+settings", text, re.I):
            hits.append(path.name)
    assert hits, (
        "settings の confirm_dialogs_enabled 行を削除する"
        "マイグレーションがありません")


def test_migration_removes_stored_confirm_row(scratch_confirm_db):
    conn = scratch_confirm_db
    rows = conn.execute(
        "SELECT value FROM settings WHERE key = 'confirm_dialogs_enabled'"
    ).fetchall()
    assert rows == [], f"confirm_dialogs_enabled 行が残っています: {rows}"


@pytest.fixture()
def scratch_confirm_db():
    """confirm_dialogs_enabled 行を持つ DB に、行を削除する
    マイグレーション（0006）を再適用（0006 の直前の 0005 まで
    downgrade → upgrade head）した使い捨て DB。

    head が 0007 になったため、downgrade -1 では 0007 しか
    再適用されず 0006 の削除が走らない。そのため 0006 の直前まで
    巻き戻す。"""
    import subprocess
    import sys

    import psycopg
    from psycopg.conninfo import conninfo_to_dict, make_conninfo

    from conftest import (DB_AVAILABLE, TEST_DB_URL, WEB_DIR,
                          run_alembic_upgrade, scratch_db_url)
    if not DB_AVAILABLE:
        pytest.skip("test database not available (set TEST_DATABASE_URL)")
    base = conninfo_to_dict(TEST_DB_URL).get("dbname") or "stock_test"
    scratch = f"{base}_i295_scratch"
    parts = conninfo_to_dict(TEST_DB_URL)
    parts["dbname"] = "postgres"
    admin_info = make_conninfo(**parts)
    with psycopg.connect(admin_info, autocommit=True) as admin:
        admin.execute(f'DROP DATABASE IF EXISTS "{scratch}"')
        admin.execute(f'CREATE DATABASE "{scratch}"')
    try:
        url = scratch_db_url(scratch)
        run_alembic_upgrade(url)
        conn = psycopg.connect(url)
        conn.execute(
            "INSERT INTO settings(key, value)"
            " VALUES ('confirm_dialogs_enabled', 'false')"
            " ON CONFLICT(key) DO UPDATE SET value = EXCLUDED.value")
        conn.commit()
        # 行を削除する 0006 を含めて巻き戻し、再適用する。
        import os
        env = dict(os.environ, DATABASE_URL=url)
        for args in (["downgrade", "0005_candidate_priority"],
                     ["upgrade", "head"]):
            result = subprocess.run(
                [sys.executable, "-m", "alembic", "-c",
                 str(WEB_DIR / "alembic.ini"), *args],
                cwd=WEB_DIR, env=env, capture_output=True, text=True,
                timeout=180)
            assert result.returncode == 0, (
                f"alembic {' '.join(args)} が失敗しました:\n"
                f"{result.stdout}\n{result.stderr}")
        yield conn
        conn.close()
    finally:
        with psycopg.connect(admin_info, autocommit=True) as admin:
            admin.execute(f'DROP DATABASE IF EXISTS "{scratch}"')


# ============================================================ 4. トークン外の色

def test_css_has_no_off_token_hex_colours():
    for hex_value in ("#7a879c", "#43506a", "#aebdd2"):
        assert hex_value not in CSS, f"{hex_value} が app.css に残っています"


def test_css_uses_tokens_for_former_hex_spots():
    assert "var(--color-ink-faint)" in _css_rule(".memo-tip")
    assert "var(--color-ink-sub)" in _css_rule(".tag")
    filters_rule = next(body for sel, body in _css_rules()
                        if ".filters > label" in sel)
    assert "var(--color-border-input)" in filters_rule
    assert "#aebdd2" not in filters_rule


def test_hover_on_dark_token_defined_and_used():
    assert _root_vars().get("--color-hover-on-dark") == "rgba(255,255,255,.14)"
    assert "var(--color-hover-on-dark)" in _css_rule("#sidebar-toggle:hover")


def test_settings_inline_colour_uses_token():
    text = _tpl("settings.html")
    assert "#43506a" not in text
    # 保存エラーはインラインエラー案B（#788）で、色はクラス側の
    # トークンに寄せる（インラインの色指定は持たない）。
    assert "color:var(--color-danger)" not in text
    assert "inline-error" in text


def test_design_token_table_has_hover_on_dark():
    # トークン名と用途は第2節、値の正はフロントマター colors（#695）。
    section2 = DESIGN.split("## 2. カラー", 1)[1].split("\n## ", 1)[0]
    assert "hover-on-dark" in section2
    frontmatter = DESIGN.split("---", 2)[1]
    assert "hover-on-dark" in frontmatter
    assert "rgba(255, 255, 255, .14)" in frontmatter


# ============================================================ 5. 余白の段外値

def test_css_spacing_steps_aligned():
    assert "margin: 6px 0 12px" in _css_rule(".addform")
    assert "margin-top: 20px" in _css_rule(".dlg-btns")


def test_dashboard_spacing_aligned():
    text = _tpl("dashboard.html")
    assert "margin: 6px 0 10px" in text
    assert "margin: 4px 0 10px" not in text
    assert "gap:18px" not in text and "gap: 18px" not in text
    assert "gap:20px" in text or "gap: 20px" in text
    # The 20px gap now lives on the policy-filter container itself
    # (the per-dialog JS that used to set style.gap was removed
    # with the judgment dialog; policy checks come from base.html).
    assert 'id="f-policy-checks" style="display:flex; align-items:center; gap:20px"' in text


def test_candidates_js_gap_aligned():
    text = _tpl("candidates.html")
    assert "'18px'" not in text and '"18px"' not in text
    assert text.count("style.gap = '20px'") == 4


def test_orders_spacing_aligned():
    text = _tpl("orders.html")
    assert "margin:4px 0 12px" not in text and "margin: 4px 0 12px" not in text
    assert text.count("margin:6px 0 12px") + text.count(
        "margin: 6px 0 12px") == 3
    assert "gap:18px" not in text
    assert "gap:20px" in text or "gap: 20px" in text


def test_component_catalog_gap_aligned():
    text = _tpl("component_catalog.html")
    assert "gap:18px" not in text
    assert "gap:20px" in text or "gap: 20px" in text


# ============================================================ 6. .sub 改名

def test_css_subbtn_rule_keeps_declarations():
    body = _css_rule("button.subbtn")
    assert "background: var(--color-surface)" in body
    assert "color: var(--color-navy)" in body
    assert "var(--color-border-input)" in body
    selectors = [sel for sel, _ in _css_rules()]
    assert "button.sub" not in selectors


def test_base_js_uses_subbtn_class():
    text = _tpl("base.html")
    assert text.count("className = 'subbtn'") == 3
    assert "className = 'sub'" not in text


def test_component_catalog_uses_subbtn():
    text = _tpl("component_catalog.html")
    assert text.count('class="subbtn"') == 8
    assert 'class="sub"' not in text


# ============================================================ 7. プレースホルダ

def test_import_placeholders_use_example_format():
    text = _tpl("dashboard.html")
    for placeholder in ("例：銘柄コード", "例：口座", "例：平均取得単価", "例：株数"):
        assert f'placeholder="{placeholder}"' in text, placeholder
    for old in ('placeholder="コード"', 'placeholder="口座"',
                'placeholder="平均取得単価"', 'placeholder="株数"'):
        assert old not in text


# ============================================================ 8. グラフの区切り色

def test_summary_chart_border_uses_surface_token():
    text = _tpl("summary.html")
    assert "borderColor: '#fff'" not in text
    assert 'borderColor: "#fff"' not in text
    assert "--color-surface" in text
    assert "getComputedStyle" in text
    # --color-surface を読んだ値が borderColor に渡ること。
    assert re.search(r"getComputedStyle[\s\S]{0,300}--color-surface", text)
    assert re.search(r"borderColor:\s*[A-Za-z_$][\w$]*", text)


# ============================================================ 9. ラベルフォールバック

def test_kind_label_unknown_returns_unknown():
    from app.routes.pages.stock_detail import _kind_label
    assert _kind_label({"kind": "unknown_kind_xyz",
                        "source_type": "manual"}) == "不明"
    assert _kind_label({"kind": "something_new"}) == "不明"


def test_kind_label_known_still_translated():
    from app.routes.pages.stock_detail import _kind_label
    assert _kind_label({"kind": "buy", "source_type": "buy_lot"}) == "買い連動"
    assert _kind_label({"kind": "transfer",
                        "source_type": "reprice"}) == "単価付け替え"


def test_stock_detail_unknown_kind_and_source_show_unknown(client, db):
    import datetime

    # 保有イベント画面の廃止後は、銘柄詳細画面のイベント列で確認する。
    # シードは本ファイル内で完結させる（旧画面テストのヘルパーは廃止）。
    seed_settings(db)
    db.execute(
        "INSERT INTO stocks(code, name, market) VALUES ('9999', 'テスト銘柄', '東証')"
        " ON CONFLICT(code) DO NOTHING")
    for kind, source, on, delta in (
            ("baseline", "manual", datetime.date(2026, 1, 10), None),
            ("unknown_kind_xyz", "unknown_src_xyz", datetime.date(2026, 1, 11), 10)):
        db.execute(
            "INSERT INTO holding_events(code, account_type, broker, kind,"
            " source_type, event_date, delta_shares, price, abs_shares,"
            " abs_avg_price, shares_after, avg_price_after)"
            " VALUES ('9999', '特定', 'テスト証券', %s, %s, %s, %s, %s,"
            " %s, %s, %s, %s)",
            (kind, source, on, delta, 1000 if delta else None,
             100 if not delta else None, 800 if not delta else None,
             100, 800))
    db.commit()
    r = client.get("/stocks/9999")
    assert r.status_code == 200, r.status_code
    assert "不明" in r.text
    assert "unknown_kind_xyz" not in r.text
    assert "unknown_src_xyz" not in r.text


# ============================================================ 10. 「廃止」はタグだけ

def test_benefit_cell_abolished_shows_tag_only():
    text = _tpl("_macros.html")
    m = re.search(r"macro benefit_cell.*?endmacro", text, re.S)
    assert m, "benefit_cell マクロがありません"
    macro = m.group(0)
    assert '<span class="tag">廃止</span>' in macro
    assert "muted-gray" not in macro, macro


def test_benefit_cell_rendered_tag_only(client, db):
    seed_settings(db)
    seed_stock_holding(db)
    db.execute("UPDATE benefits SET benefit_status = '廃止' WHERE code = '9999'")
    db.execute("INSERT INTO candidates(code) VALUES ('9999')")
    db.commit()
    # 「廃止」はマスタ一覧に出ない（#614）ため候補画面で見る。
    page = client.get("/candidates").text
    assert '<span class="tag">廃止</span>' in page
    assert '<span class="muted-gray">廃止</span>' not in page


# ============================================================ 11. 入力欄の共通ルール

def test_common_input_rule_includes_select_and_textarea():
    selector = next(sel for sel, _ in _css_rules()
                    if "input[type=text]" in sel)
    parts = [p.strip() for p in selector.split(",")]
    assert "select" in parts, selector
    assert "textarea" in parts, selector


def test_design_input_entry_mentions_select_and_textarea():
    section6 = DESIGN.split("## 6. 部品目録", 1)[1].split("\n## ", 1)[0]
    m = re.search(r"\*\*入力欄\*\*：([^\n]+)", section6)
    assert m, "DESIGN.md 第6節に入力欄の条文がありません"
    entry = m.group(1)
    assert "select" in entry and "textarea" in entry, entry
