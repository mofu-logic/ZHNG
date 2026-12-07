"""保有銘柄一覧の是正（画面名・買付日列削除・主アクション配置・
ラジオ/チェックボックスのラベル型・追加フォームの名前解決）。

仕様の正本は docs/screens/holdings.md と DESIGN.md。本ファイルは
次の5点を固定する:

1. 画面名「保有株一覧」→「保有銘柄一覧」（サイドバー、master の
   ヘルプ文言、dashboard.py の docstring、dashboard のボタン・
   ダイアログタイトル・空状態文言）。KPI「保有株 評価額合計」と
   「保有株数」は変更しない。
2. 「買付日」列の削除（見出し・行セル・ソートキー）。
   sort=purchase_date はエラーにならず既定の並びになる。
3. 主アクション（追加・インポート）はフィルタより上。
4. .addform のラジオ/チェックボックスのラベルは横並び
   （縦積みラベルの対象外）。
5. 追加フォームの名前解決専用エンドポイント
   GET /api/v1/stocks/resolve/{code}: マスタ優先、無ければ取得、
   引けない場合は 404、形式不正は 422。価格は要求しない。
   追加ダイアログは解決表示欄を持ち、確定ボタンは「追加する」で
   初期状態は押せない。
"""
import re
from pathlib import Path

import pytest
from conftest import seed_settings, seed_stock_holding

from app import main
from test_fetch import make_fake_client
from test_candidates import _named_fake_client

REPO_ROOT = Path(__file__).resolve().parent.parent
DASHBOARD = REPO_ROOT / "web" / "app" / "templates" / "dashboard.html"
DASHBOARD_ROWS = (
    REPO_ROOT / "web" / "app" / "templates" / "dashboard_rows.html"
)
DASHBOARD_PY = (
    REPO_ROOT / "web" / "app" / "routes" / "pages" / "dashboard.py"
)
BASE = REPO_ROOT / "web" / "app" / "templates" / "base.html"
MASTER = REPO_ROOT / "web" / "app" / "templates" / "master.html"
APP_CSS = REPO_ROOT / "web" / "app" / "static" / "app.css"


# ------------------------------------------------------------ 1. 画面名

def test_sidebar_uses_new_screen_name(client, db):
    seed_settings(db)
    page = client.get("/").text
    assert 'title="保有銘柄一覧"' in page
    assert '<span class="side-label">保有銘柄一覧</span>' in page
    assert "保有株一覧" not in page


def test_master_help_uses_new_screen_name(client, db):
    seed_settings(db)
    page = client.get("/master").text
    assert "保有株一覧" not in page
    assert page.count("保有銘柄一覧") >= 2  # サイドバー + ヘルプ文言


def test_dashboard_docstring_uses_new_screen_name():
    assert "保有銘柄一覧" in DASHBOARD_PY.read_text(encoding="utf-8")
    assert "保有株一覧" not in DASHBOARD_PY.read_text(encoding="utf-8")


def test_dashboard_labels_use_new_name(client, db):
    seed_settings(db)
    page = client.get("/").text
    assert "保有銘柄の追加" in page
    assert "保有銘柄のインポート" in page
    assert "保有株の追加" not in page
    assert "保有株のインポート" not in page
    # 空状態（保有0件）
    assert "保有銘柄はまだありません。" in page
    assert "選択した条件に合う保有銘柄はありません。" in page
    assert "保有株はまだありません。" not in page


def test_kpi_labels_unchanged(client, db):
    seed_settings(db)
    seed_stock_holding(db)
    page = client.get("/").text
    assert "保有株 評価額合計" in page
    assert "保有株数" in page  # KPI のツールチップ（株数の意）


# ------------------------------------------------------------ 2. 買付日列

def test_no_purchase_date_column(client, db):
    seed_settings(db)
    seed_stock_holding(db)
    page = client.get("/").text
    assert "買付日" not in page
    assert 'data-sort="purchase_date"' not in page
    assert "purchase_date" not in DASHBOARD_ROWS.read_text(
        encoding="utf-8")


def test_purchase_date_sort_falls_back_to_default(client, db):
    seed_settings(db)
    seed_stock_holding(db, code="9999")
    seed_stock_holding(db, code="1111", name="別銘柄")
    r = client.get("/holdings/rows?sort=purchase_date&dir=desc")
    assert r.status_code == 200
    # 既定の並び（銘柄コード順）になる
    assert r.text.index("1111") < r.text.index("9999")


def test_judgment_date_column_remains(client, db):
    seed_settings(db)
    seed_stock_holding(db)
    page = client.get("/").text
    assert 'data-sort="judgment_on"' in page
    assert "判断日" in page


# ------------------------------------------------------------ 3. 主アクション配置

def test_main_actions_above_filters(client, db):
    seed_settings(db)
    page = client.get("/").text
    assert page.index('id="holding-add-open"') < page.index(
        'class="filters"')
    assert page.index('id="holding-import-open"') < page.index(
        'class="filters"')


# ------------------------------------------------------------ 4. ラベル型

def test_addform_radio_checkbox_labels_are_horizontal():
    css = APP_CSS.read_text(encoding="utf-8")
    # ラジオ/チェックボックスを含むラベルは縦積みにしない規則がある
    assert re.search(
        r"\.addform\s+label:has\(input\[type=\"(?:radio|checkbox)\"\]\)"
        r"\s*\{[^}]*flex-direction:\s*row",
        css,
    ), "ラジオ/チェックボックスのラベルを横並びにする CSS 規則がない"


# ------------------------------------------------------------ 5. 名前解決

def test_resolve_from_master_without_fetch(client, db, monkeypatch):
    seed_stock_holding(db, code="9999", name="マスタ銘柄")
    def _boom(*a, **k):
        raise AssertionError("マスタにあるのに取得へ行った")
    monkeypatch.setattr(
        "app.routes.master.fetch_one_quote", _boom, raising=False)
    r = client.get("/api/v1/stocks/resolve/9999")
    assert r.status_code == 200
    assert r.json() == {"code": "9999", "name": "マスタ銘柄"}


def test_resolve_fetches_when_not_in_master(client, db, monkeypatch):
    monkeypatch.setattr(main.httpx, "AsyncClient", _named_fake_client())
    r = client.get("/api/v1/stocks/resolve/7777")
    assert r.status_code == 200
    assert r.json()["name"] == "テスト候補(株)"
    # 解決だけではマスタへ登録しない（登録は POST /holdings の仕事）
    assert db.execute(
        "SELECT count(*) c FROM stocks WHERE code='7777'"
    ).fetchone()["c"] == 0


def test_resolve_not_found_is_404_with_detail(client, db, monkeypatch):
    monkeypatch.setattr(
        main.httpx, "AsyncClient", make_fake_client(fail_codes=("0000",))
    )
    r = client.get("/api/v1/stocks/resolve/0000")
    assert r.status_code == 404
    assert r.json().get("detail")


def test_resolve_bad_format_is_422(client, db):
    assert client.get("/api/v1/stocks/resolve/ab").status_code == 422
    assert client.get("/api/v1/stocks/resolve/12-4").status_code == 422


def test_add_dialog_has_resolution_ui_and_verb_button(client, db):
    seed_settings(db)
    page = client.get("/").text
    assert 'id="holding-add-preview"' in page
    assert 'id="holding-add-save"' in page
    # 確定ボタンは動詞形「追加する」で、初期状態は無効
    m = re.search(r'<button[^>]*id="holding-add-save"[^>]*>([^<]*)</button>',
                  page)
    assert m is not None and m.group(1).strip() == "追加する"
    assert "disabled" in m.group(0)
    # 名前解決エンドポイントへの配線がある
    assert "/api/v1/stocks/resolve/" in page
