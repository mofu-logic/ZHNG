"""銘柄コードの外部リンク化（Issue #784）のテスト。

仕様（Issue #784 本文が正）:
- AI相談の結果画面（consultation.html）の見出しの銘柄コードと
  「銘柄」行の銘柄コードを、既存の code_link マクロ
  （https://finance.yahoo.co.jp/quote/{code}、別タブ、
  rel="noopener noreferrer"）で描く。
- サマリー（summary.html）の「取得できなかった銘柄」注記中の
  銘柄コードも code_link で描く。
- それ以外の表示コード（入力欄・ボタン属性・ダイアログ文言・
  ツールチップ・ページタイトル・銘柄が見つからない旨の注記）は
  現行どおり。

Red の見込み（実装前の現行コード）:
- AI相談画面の見出し・「銘柄」行のコードは素のテキスト、
  サマリーの失敗注記のコードも素のテキストのため、
  リンクが無いという仕様未達として失敗する。
"""
from datetime import date

from bs4 import BeautifulSoup

from app.core import ai_ir_check as ir
from conftest import seed_settings, seed_stock_holding

TODAY = date(2026, 12, 16)


def _assert_code_link(a, code):
    assert a is not None, f"{code} のコード外部リンクがありません"
    assert a.get("href") == f"https://finance.yahoo.co.jp/quote/{code}", a
    assert a.get_text(strip=True) == code, a
    assert a.get("target") == "_blank", a
    assert set(a.get("rel") or []) == {"noopener", "noreferrer"}, a


def _code_links(root, code):
    return [
        a for a in root.find_all("a")
        if a.get("href") == f"https://finance.yahoo.co.jp/quote/{code}"
    ]


# ---------------------------------------------------------- AI相談画面

def test_consultation_heading_and_stock_row_code_are_external_links(
        client, db):
    seed_stock_holding(db, code="9999", name="テスト銘柄")
    row = db.execute(
        "INSERT INTO ai_consultations(code, skill_name, skill_markdown,"
        " connection_name, model, context, request, answer,"
        " elapsed_seconds, status)"
        " VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)"
        " RETURNING id",
        ("9999", "テストスキル", "スキル本文", "テスト接続",
         "fake-model-1", "文脈", "要望テキスト", "回答本文", 1.5,
         "succeeded"),
    ).fetchone()
    db.commit()

    page = client.get(f"/consultations/{row['id']}")
    assert page.status_code == 200, page.text[:400]
    soup = BeautifulSoup(page.text, "html.parser")

    # 見出しのコード（span.code の中）
    h1 = soup.find("h1")
    assert h1 is not None
    heading_links = _code_links(h1, "9999")
    assert len(heading_links) == 1, h1
    _assert_code_link(heading_links[0], "9999")
    span = h1.find("span", class_="code")
    assert span is not None and span.find("a") is heading_links[0], h1

    # 「銘柄」行のコード（名前（コード）の括弧の中）
    stock_row = None
    for tr in soup.find_all("tr"):
        th = tr.find("th")
        if th is not None and th.get_text(strip=True) == "銘柄":
            stock_row = tr
            break
    assert stock_row is not None
    row_links = _code_links(stock_row, "9999")
    assert len(row_links) == 1, stock_row
    _assert_code_link(row_links[0], "9999")
    assert "テスト銘柄" in stock_row.get_text(), stock_row


# ---------------------------------------------------------- サマリー失敗注記

def test_summary_ir_failure_note_code_is_external_link(client, db):
    seed_settings(db)
    seed_stock_holding(db, code="1111", name="銘柄A")
    seed_stock_holding(db, code="2222", name="銘柄B")
    db.execute(
        "INSERT INTO ai_connections(name, endpoint, api_key, model,"
        " tools_enabled) VALUES (%s, 'http://model.invalid/v1', NULL,"
        " 'model-a', TRUE)",
        ("接続A",),
    )
    db.commit()
    with ir.db() as conn:
        run = ir.start_ir_check(conn)

    def check_one(connection, code, name, today):
        if code == "1111":
            return {"impact": "高", "summary": "上方修正",
                    "content": "営業利益を上方修正した。",
                    "pdf_url": "https://example.co.jp/a.pdf"}
        raise RuntimeError("APIに接続できませんでした: ConnectError")

    ir.run_ir_check(run["id"], today=TODAY, check_one=check_one)

    page = client.get("/summary")
    assert page.status_code == 200, page.text[:400]
    soup = BeautifulSoup(page.text, "html.parser")
    notes = [
        div for div in soup.find_all("div", class_="note")
        if "取得できなかった銘柄" in div.get_text()
    ]
    assert len(notes) == 1, page.text[:2000]
    note = notes[0]
    links = _code_links(note, "2222")
    assert len(links) == 1, note
    _assert_code_link(links[0], "2222")
    # 銘柄名と理由は従来どおり注記に残る。
    assert "銘柄B" in note.get_text(), note
    assert "接続できません" in note.get_text(), note
