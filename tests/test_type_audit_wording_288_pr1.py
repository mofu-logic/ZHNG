"""Issue #288 PR-1: 文言・形式の束ね（項目5〜12）の期待を定義する。

実装前はすべて期待した理由で失敗する（Red）ことが前提。
静的照合は既存の test_button_system.py 等の流儀（テンプレート／
ソースを読み、意味のあるフックだけを固定する）に倣う。
マスタ登録日のサーバ側ソートだけは DB を使う振る舞いテストにする。
"""
from conftest import seed_dividend
import re
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
TEMPLATES = REPO_ROOT / "web" / "app" / "templates"
PAGES_MASTER = REPO_ROOT / "web" / "app" / "routes" / "pages" / "master.py"


def _read(name):
    return (TEMPLATES / name).read_text(encoding="utf-8")


def _compact(text):
    return "".join(text.split())


# ------------------------------------------------- 5. settings 読み取り専用欄

def test_settings_readonly_monthly_income_uses_surface_hover_bg():
    src = _read("settings.html")
    m = re.search(r'<input[^>]*name="target_monthly_income"[^>]*>', src)
    assert m, "settings.html に target_monthly_income の入力欄がない"
    tag = _compact(m.group(0))
    assert "background:var(--color-surface-hover)" in tag, (
        "読み取り専用入力欄の背景は #eef1f6 ではなく "
        "var(--color-surface-hover) を使う"
    )
    assert "#eef1f6" not in tag


# ------------------------------------------------- 6. data 進捗表記

def test_data_history_progress_uses_fullwidth_slash_format():
    src = _read("data.html")
    # 件の前に空白がある書式が正なので、空白なしの形が原文に無い
    # ことを見る（_compact は空白を消すため、この区別には使えない）。
    assert "／{{ r.total_count }}件" not in src
    assert "／{{r.total_count}}件" in src or "／" in src
    # 表セル: 「n／総数 件 完了」（全角スラッシュ、件の前に空白）
    assert re.search(
        r"\{\{\s*r\.done_count or 0\s*\}\}／\{\{\s*r\.total_count\s*\}\} 件 完了",
        src,
    ), "取得履歴の進捗は『n／総数 件 完了』形式にする"
    assert not re.search(
        r"\{\{\s*r\.done_count or 0\s*\}\}/\{\{\s*r\.total_count", src
    ), "半角スラッシュの進捗表記が残っている"


def test_data_status_line_progress_uses_fullwidth_slash_format():
    src = _read("data.html")
    m = re.search(r"statusEl\.textContent[^\n]*", src)
    assert m, "data.html に状態行の進捗表記がない"
    line = m.group(0)
    assert "／" in line, "状態行の進捗も全角スラッシュを使う"
    assert " 件 完了" in line, "状態行の進捗は『n／総数 件 完了』形式にする"
    assert "'/'" not in line and '"/"' not in line and "+ '/' +" not in line
    assert "'/' +" not in line and "/'" not in line.replace("／", "")


# ------------------------------------------------- 7・8. dashboard 文言

def test_dashboard_column_heading_is_annual_dividend_forecast():
    src = _read("dashboard.html")
    assert "年間配当予想" in src
    assert "配当額予想" not in src


def test_dashboard_search_placeholder_says_stock_code():
    src = _read("dashboard.html")
    assert 'placeholder="銘柄名・銘柄コード"' in src
    assert 'placeholder="銘柄名・コード"' not in src


# ------------------------------------------------- 9. history ダイアログ題

def test_history_add_dialog_titles_use_verb_form():
    src = _read("orders.html")
    assert re.search(
        r'id="buy-add-title"[^>]*>\s*買い注文を追加\s*<', src
    ), "購入ダイアログのタイトルは「買い注文を追加」"
    assert re.search(
        r'id="sell-add-title"[^>]*>\s*売り注文を追加\s*<', src
    ), "売却ダイアログのタイトルは「売り注文を追加」"
    assert "購入の追加" not in src
    assert "売却の追加" not in src


# ------------------------------------------------- 10. candidates プレビュー失敗

def test_candidates_preview_failure_uses_dekimasen_deshita_form():
    src = _read("candidates.html")
    assert "銘柄が見つかりませんでした" not in src, (
        "名前解決の失敗で「銘柄が見つかりませんでした」を使わない"
    )
    # 名前解決は候補プレビューから銘柄解決
    # （/api/v1/stocks/resolve/）へ置き換わり、404 の専用分岐は
    # 無くなった。失敗文言の在り処は、名前解決ハンドラが共通
    # ヘルパー apiFailureMessage へ渡すフォールバック文言に移った
    # ため、その呼び出しだけを取り出して形を見る（サーバの
    # detail がある場合は detail が優先されるのが共通ヘルパーの
    # 契約で、フォールバック文言は detail が無いときの形を守る）。
    assert "/api/v1/stocks/resolve/" in src, (
        "candidates.html に銘柄解決への配線がない"
    )
    m = re.search(
        r"apiFailureMessage\(err, r\.status, '([^']+)'\)", src
    )
    assert m, "candidates.html に名前解決失敗時の文言がない"
    fallback = m.group(1)
    assert "できませんでした" in fallback, (
        "名前解決失敗文言は「〜できませんでした」形にする"
    )
    assert "見つかりませんでした" not in fallback


# ------------------------------------------------- 11. history 買い表 買い契機

def test_history_buys_trigger_note_uses_memo_tip():
    src = _read("orders_buys_rows.html")
    assert "memo_tip(b.trigger_note)" in src, (
        "買い契機列は memo_tip マクロで描画する（メモ列と同じ流儀）"
    )
    assert not re.search(r"<td>\{\{\s*b\.trigger_note", src), (
        "買い契機が素の {{ b.trigger_note }} で描画されている"
    )


# ------------------------------------------------- 12. master 登録日は独立列

def test_master_rows_code_cell_has_no_registration_second_line():
    src = _read("master_rows.html")
    assert "登録 {{" not in src and "登録{{" not in src
    assert "<br>" not in src.split("code_link")[1].split("</td>")[0] if "code_link" in src else False, (
        "銘柄コードセルに <br> の2行目（登録日）を入れない"
    )


def test_master_rows_created_on_is_its_own_cell():
    src = _read("master_rows.html")
    cells = re.findall(r"<td[^>]*>.*?</td>", src, re.S)
    created_cells = [c for c in cells if "created_on" in c]
    assert created_cells, "登録日（created_on）を独立したセルで表示する"
    for cell in created_cells:
        assert "code_link" not in cell, "登録日セルと銘柄コードセルは分ける"


def test_master_header_has_sortable_created_on_column():
    src = _read("master.html")
    m = re.search(r"<th[^>]*data-sort=\"created_on\"[^>]*>([^<]*)</th>", src)
    assert m, "master.html に data-sort=\"created_on\" の見出しがない"
    assert "登録日" in m.group(1)
    assert "sortable" in m.group(0)


def test_master_server_sort_map_includes_created_on():
    src = PAGES_MASTER.read_text(encoding="utf-8")
    assert re.search(r'"created_on"\s*:', src), (
        "サーバ側ソートの対象に created_on を含める"
    )
    assert re.search(r'"created_on"\s*:\s*[^,\n]*created_on', src)


def _seed_master_created_on(db):
    rows = [
        ("3101", "2026-03-01"),
        ("3102", "2026-01-15"),
        ("3103", "2026-02-10"),
    ]
    for code, created in rows:
        db.execute(
            "INSERT INTO stocks(code, name, market) VALUES (%s, %s, '東証')",
            (code, f"銘柄{code}"),
        )
        db.execute(
            "INSERT INTO benefits(code, benefit_status, created_on)"
            " VALUES (%s, 'あり', %s)",
            (code, created),
        )
        seed_dividend(db, code, 0)
    db.commit()


def _master_row_codes(fragment):
    return re.findall(r"quote/(\d{4})", fragment)


def test_master_rows_sort_by_created_on_server_side(client, db):
    _seed_master_created_on(db)
    r = client.get("/master/rows", params={"sort": "created_on", "dir": "asc"})
    assert r.status_code == 200, r.text
    assert _master_row_codes(r.text) == ["3102", "3103", "3101"]
    r = client.get("/master/rows", params={"sort": "created_on", "dir": "desc"})
    assert r.status_code == 200, r.text
    assert _master_row_codes(r.text) == ["3101", "3103", "3102"]


def test_master_page_shows_created_on_as_separate_column(client, db):
    _seed_master_created_on(db)
    page = client.get("/master").text
    assert "登録日" in page
    assert "登録 2026-" not in page, "コードセルの2行目表示が残っている"
    # 登録日はコードと同じセルではなく独立したセルに出る
    assert not re.search(r"quote/3101[^<]*</a><br>", page)
