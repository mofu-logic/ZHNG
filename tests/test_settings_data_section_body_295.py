"""Issue #295 決定30の残件: 設定画面（/settings）とデータ更新画面
（/data）の節構成（.section-body）とインライン余白の是正テスト。

仕様（Issue #295 決定30の残件、担当指示で渡された変更仕様）:
1. 各節（h2 見出し）の中身が <div class="section-body"> で包まれる。
   他画面（summary.html 等）の既存パターンと同じ形で、h2 の次の
   兄弟要素が div.section-body で、その中にその節の表・フォーム・
   注記が入る。
   - 設定の節: KPI／データ取得／優待／証券会社（一般タブ）、
     ログ／OpenTelemetry連携／開発者向け（システムタブ、#567）、
     AIモデル接続／AIスキル／要望テンプレート（AIタブ）
   - データ更新の節: 取得履歴（直近3回）／日次データ（直近3回）／
     最新の取得値
2. 両テンプレート内のインライン余白（style 属性内の margin 指定）が
   無くなり、共通CSS（app.css）側へ移る。余白以外のインライン指定
   （width、display、color 等）は対象外。
3. 見た目・振る舞いは変わらない（余白の値は現行どおり）。

描画済みHTMLの構造確認は tests/test_summary_sections_295.py の
流儀（BeautifulSoup）、テンプレート原文の確認は
tests/test_issue295_headings_small_fixes.py の流儀に合わせる。
"""
import re
from pathlib import Path

import pytest
from bs4 import BeautifulSoup

from conftest import seed_settings

REPO_ROOT = Path(__file__).resolve().parent.parent
TEMPLATES = REPO_ROOT / "web" / "app" / "templates"

SETTINGS_SECTIONS = [
    "KPI",
    "データ取得",
    "優待",
    "ログ",
    "OpenTelemetry連携",
    "開発者向け",
    "AIモデル接続",
    "AIスキル",
    "要望テンプレート",
    "証券会社",
]

# タブ分割（#419、#567）後の各タブの節。
AI_SECTIONS = ["AIモデル接続", "AIスキル", "要望テンプレート"]
SYSTEM_SECTIONS = ["ログ", "OpenTelemetry連携", "開発者向け"]
GENERAL_SECTIONS = ["KPI", "データ取得", "優待", "証券会社"]

DATA_SECTIONS = [
    "取得履歴（直近3回）",
    "日次データ（直近3回）",
    "最新の取得値",
]


def _tpl(name):
    return (TEMPLATES / name).read_text(encoding="utf-8")


def _soup(page_html):
    return BeautifulSoup(page_html, "html.parser")


def _h2_titles(page_html):
    soup = _soup(page_html)
    return [h.get_text(strip=True) for h in soup.find_all("h2")]


def _section_body(page_html, heading):
    """見出し（h2）の次の兄弟要素である div.section-body を返す。

    h2 の直後の要素（空白テキストを除く最初の兄弟要素）が
    div.section-body でなければ AssertionError にする。
    """
    soup = _soup(page_html)
    for h in soup.find_all("h2"):
        if h.get_text(strip=True) != heading:
            continue
        for sib in h.next_siblings:
            if isinstance(sib, str):
                if sib.strip():
                    break
                continue
            assert getattr(sib, "name", None) == "div" and (
                "section-body" in (sib.get("class") or [])
            ), (
                f"節「{heading}」の h2 の次の兄弟要素が"
                f" div.section-body ではありません: {sib!r}"
            )
            return sib
        raise AssertionError(
            f"節「{heading}」の h2 の次に兄弟要素がありません")
    raise AssertionError(f"見出しが見つかりません: {heading}")


def _input_names(body):
    return [el.get("name") for el in body.find_all("input")]


# ============================================================ 設定: 節構成

def test_settings_section_order(client, db):
    seed_settings(db)
    general_titles = _h2_titles(client.get("/settings").text)
    assert general_titles == GENERAL_SECTIONS
    ai_titles = _h2_titles(client.get("/settings?tab=ai").text)
    assert ai_titles == AI_SECTIONS
    system_titles = _h2_titles(
        client.get("/settings?tab=system").text)
    assert system_titles == SYSTEM_SECTIONS


@pytest.mark.parametrize("heading", SETTINGS_SECTIONS)
def test_settings_each_section_has_section_body(client, db, heading):
    seed_settings(db)
    if heading in AI_SECTIONS:
        path = "/settings?tab=ai"
    elif heading in SYSTEM_SECTIONS:
        path = "/settings?tab=system"
    else:
        path = "/settings"
    body = _section_body(client.get(path).text, heading)
    assert body is not None


def test_settings_kpi_section_body_contains_table_and_inputs(client, db):
    seed_settings(db)
    body = _section_body(client.get("/settings").text, "KPI")
    assert body.find("table") is not None, "KPI 節の表が .section-body の外にあります"
    for name in ("tax_rate_pct", "target_dividend_total",
                 "target_monthly_income", "target_yield_buy_pct",
                 "target_yield_now_pct", "target_yield_portfolio_pct"):
        assert name in _input_names(body), (
            f"KPI 節の入力欄 {name} が .section-body の中にありません")


def test_settings_fetch_section_body_contains_input_and_note(client, db):
    seed_settings(db)
    body = _section_body(client.get("/settings").text, "データ取得")
    assert body.find("table") is not None
    assert "fetch_start_time" in _input_names(body)
    notes = [n.get_text(strip=True) for n in body.find_all(class_="note")]
    assert any("夜間バッチを開始する時刻" in n for n in notes), notes


def test_settings_benefit_section_body_contains_input_and_note(client, db):
    seed_settings(db)
    body = _section_body(client.get("/settings").text, "優待")
    assert body.find("table") is not None
    assert "benefit_deadline_alert_days" in _input_names(body)
    notes = [n.get_text(strip=True) for n in body.find_all(class_="note")]
    assert any("優待メモの申込期限" in n for n in notes), notes


def test_settings_log_section_body_contains_input_and_note(client, db):
    seed_settings(db)
    body = _section_body(client.get("/settings?tab=system").text, "ログ")
    assert body.find("table") is not None
    assert "log_retention_days" in _input_names(body)
    notes = [n.get_text(strip=True) for n in body.find_all(class_="note")]
    assert any("動作ログは" in n for n in notes), notes


def test_settings_otel_section_body_contains_inputs_and_note(client, db):
    seed_settings(db)
    body = _section_body(client.get("/settings?tab=system").text, "OpenTelemetry連携")
    assert body.find("table") is not None
    assert "otel_enabled" in _input_names(body)
    assert "otel_endpoint" in _input_names(body)
    notes = [n.get_text(strip=True) for n in body.find_all(class_="note")]
    assert any("OTLP/HTTP" in n for n in notes), notes


def test_settings_developer_section_body_contains_input_and_note(client, db):
    seed_settings(db)
    body = _section_body(client.get("/settings?tab=system").text, "開発者向け")
    assert body.find("table") is not None
    assert "swagger_enabled" in _input_names(body)
    notes = [n.get_text(strip=True) for n in body.find_all(class_="note")]
    assert any("Swagger UI" in n for n in notes), notes


def test_settings_broker_section_body_contains_note_form_and_table(
        client, db):
    seed_settings(db)
    body = _section_body(client.get("/settings").text, "証券会社")
    notes = [n.get_text(strip=True) for n in body.find_all(class_="note")]
    assert any("証券会社のマスタです" in n for n in notes), notes
    form = body.find("form", id="broker-form")
    assert form is not None, "証券会社の追加フォームが .section-body の中にありません"
    assert "broker_name" in _input_names(form)
    table = body.find("table", id="brokers")
    assert table is not None, "証券会社の一覧表が .section-body の中にありません"
    headers = [th.get_text(strip=True) for th in table.find_all("th")]
    assert "証券会社名" in headers, headers


# ====================================================== データ更新: 節構成

def test_data_section_order(client, db):
    seed_settings(db)
    titles = _h2_titles(client.get("/data").text)
    assert titles == DATA_SECTIONS


@pytest.mark.parametrize("heading", DATA_SECTIONS)
def test_data_each_section_has_section_body(client, db, heading):
    seed_settings(db)
    body = _section_body(client.get("/data").text, heading)
    assert body is not None


def test_data_runs_section_body_contains_table(client, db):
    seed_settings(db)
    body = _section_body(client.get("/data").text, "取得履歴（直近3回）")
    table = body.find("table")
    assert table is not None, "取得履歴の表が .section-body の中にありません"
    headers = [th.get_text(strip=True) for th in table.find_all("th")]
    assert headers == ["開始", "終了", "進捗", "結果", "種別"], headers


def test_data_runs_section_body_contains_empty_note(client, db):
    # 取得履歴が無い状態では、空状態の注記も .section-body の中に出る。
    seed_settings(db)
    body = _section_body(client.get("/data").text, "取得履歴（直近3回）")
    notes = [n.get_text(strip=True) for n in body.find_all(class_="note")]
    assert "取得履歴はまだありません。" in notes, notes


def test_data_daily_section_body_contains_note_and_table(client, db):
    seed_settings(db)
    body = _section_body(client.get("/data").text, "日次データ（直近3回）")
    notes = [n.get_text(strip=True) for n in body.find_all(class_="note")]
    assert any("日毎に別テーブルへ保存しています" in n for n in notes), notes
    table = body.find("table")
    assert table is not None, "日次データの表が .section-body の中にありません"
    headers = [th.get_text(strip=True) for th in table.find_all("th")]
    assert headers == ["日付", "銘柄数"], headers


def test_data_daily_section_body_contains_empty_note(client, db):
    seed_settings(db)
    body = _section_body(client.get("/data").text, "日次データ（直近3回）")
    notes = [n.get_text(strip=True) for n in body.find_all(class_="note")]
    assert "日次データはまだありません。" in notes, notes


def test_data_latest_section_body_contains_table(client, db):
    seed_settings(db)
    body = _section_body(client.get("/data").text, "最新の取得値")
    table = body.find("table", id="latest-prices")
    assert table is not None, "最新の取得値の表が .section-body の中にありません"
    headers = [th.get_text(strip=True) for th in table.find_all("th")]
    assert headers == ["銘柄コード", "銘柄名", "現在値",
                       "1株配当（会社予想）", "配当予想の開示日",
                       "配当利回り", "取得日時"], headers


def test_data_latest_section_body_contains_empty_note(client, db):
    seed_settings(db)
    body = _section_body(client.get("/data").text, "最新の取得値")
    notes = [n.get_text(strip=True) for n in body.find_all(class_="note")]
    assert "最新の取得値はまだありません。" in notes, notes


# ============================================ インライン余白（style 属性）

def _style_attr_values(text):
    values = re.findall(r'style\s*=\s*"([^"]*)"', text)
    values += re.findall(r"style\s*=\s*'([^']*)'", text)
    return values


@pytest.mark.parametrize("template_name", ["settings.html", "data.html"])
def test_template_has_no_margin_in_style_attributes(template_name):
    offenders = [
        v for v in _style_attr_values(_tpl(template_name))
        if re.search(r"margin(?:-[a-z]+)?\s*:", v)
    ]
    assert offenders == [], (
        f"{template_name} の style 属性に margin 指定が残っています: "
        f"{offenders}")


@pytest.mark.parametrize("template_name", ["settings.html", "data.html"])
def test_template_source_sections_wrapped_in_section_body(template_name):
    # テンプレート原文でも、各 h2 の直後が div.section-body であること
    # （描画条件に左右されない構造の固定）。
    text = _tpl(template_name)
    headings = (SETTINGS_SECTIONS if template_name == "settings.html"
                else DATA_SECTIONS)
    for heading in headings:
        pattern = (
            r"<h2[^>]*>\s*" + re.escape(heading) + r"\s*</h2>\s*"
            r'<div class="section-body">'
        )
        assert re.search(pattern, text), (
            f"{template_name} の節「{heading}」の h2 直後が"
            " div.section-body になっていません")


# ==================================================== 振る舞いの保存

def test_settings_page_still_shows_seeded_values(client, db):
    seed_settings(db)
    r = client.get("/settings")
    assert r.status_code == 200
    assert "79685" in r.text  # シード値から算出した月あたり所得の目標
    soup = _soup(r.text)
    tax = soup.find("input", attrs={"name": "tax_rate_pct"})
    assert tax is not None
    assert tax.get("value") == "20.315"
    total = soup.find("input", attrs={"name": "target_dividend_total"})
    assert total is not None
    assert total.get("value") == "1200000"


def test_data_page_still_shows_headings_and_tables(client, db):
    seed_settings(db)
    r = client.get("/data")
    assert r.status_code == 200
    soup = _soup(r.text)
    assert [h.get_text(strip=True) for h in soup.find_all("h1")] == ["データ更新"]
    assert _h2_titles(r.text) == DATA_SECTIONS
    tables = soup.find_all("table")
    assert len(tables) == 3, f"表の数が変わっています: {len(tables)}"
    assert soup.find("table", id="latest-prices") is not None
    assert "J-Quantsの配当予想と銘柄情報を今すぐ更新" in r.text
