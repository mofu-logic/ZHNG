"""購入候補一覧の開示日3列の削除（Issue #604）のテスト。

仕様（2026-12-21、ろじさん決定）:

- 購入候補一覧から開示日3列（PBRの開示日・自己資本比率の開示日・
  ROEの開示日）を削除する。「PER（会社予想）」の明示は残す。
  開示日は銘柄詳細で見れば十分で、一覧は指標だけに絞る。
- 配当予想の開示日は削除対象ではないため残る。
- CSV の列は画面の表の表示項目と揃える既存の約束
  （web/app/routes/pages/candidates.py のコメントと
  tests/test_candidates_csv_export.py 仕様3）に従い、CSV からも
  同じ3列が消える。
- 一覧の説明文（ヘルプ）が「根拠の開示日を併記します」と
  実態と合わない説明を残さないこと。新しい文言そのものは固定しない。
- 銘柄詳細の開示日表示は残る（削除は一覧だけ）。

ルール化（AGENTS.md「判断の原則」とレビューチェックリストへの
追記）は文書であり、本ファイルのテスト対象外とする。

Red の見込み（実装前の現行コード）:
一覧・行フラグメント・CSV に開示日3列があり、説明文にも
「根拠の開示日を併記します」が残るため、削除を固定するテストは
セットアップのエラーではなく仕様未達として失敗する。
銘柄詳細のガードは現行でも合格する。
"""
import csv
import io

from bs4 import BeautifulSoup

REMOVED_HEADERS = ["PBRの開示日", "自己資本比率の開示日", "ROEの開示日"]
REMOVED_SORT_KEYS = ["pbr_disc_date", "equity_ratio_disc_date",
                     "roe_disc_date"]
# 項目ごとに違う開示日を仕込み、一覧・CSV のどこにも
# その値が現れないことを見る（配当予想の開示日 2026-05-01 とは別）。
REMOVED_DISC_DATES = ["2026-06-01", "2026-07-01", "2026-09-01"]

# 表の見出し（#956 で配当2列を外し優待の詳細列を足した形）。
EXPECTED_HEADERS = [
    "銘柄コード", "銘柄名", "優待", "現在値", "前日比",
    "配当利回り", "PER（会社予想）", "PBR",
    "自己資本比率", "ROE", "権利確定月", "優待内容",
    "優待体感額", "優待込み利回り", "方針", "優先度",
    "メモ", "希望購入価格", "判断更新日", "優待更新日", "操作",
]
# CSVには配当2列を残す（#956）。
EXPECTED_CSV_HEADERS = [
    "銘柄コード", "銘柄名", "優待", "現在値", "前日比",
    "1株配当（会社予想）", "配当予想の開示日",
    "配当利回り", "PER（会社予想）", "PBR",
    "自己資本比率", "ROE", "方針", "優先度",
    "メモ", "希望購入価格", "判断更新日",
]


def _seed_candidate(db):
    """指標と項目ごとの開示日を持つ購入候補を1件仕込む。"""
    db.execute(
        "INSERT INTO stocks(code, name, market)"
        " VALUES ('9999', 'テスト候補', '東証')")
    db.execute("INSERT INTO candidates(code) VALUES ('9999')")
    db.execute(
        "INSERT INTO daily_snapshots(code, snap_date, close_price,"
        " prev_close, dividend_forecast, dividend_disc_date,"
        " dividend_yield, per, pbr, pbr_disc_date,"
        " equity_ratio, equity_ratio_disc_date, roe, roe_disc_date)"
        " VALUES ('9999', '2026-04-01', 1100, 1000, 40, '2026-05-01',"
        " 3.64, 11, 2, '2026-06-01', 42.5, '2026-07-01',"
        " 5.4, '2026-09-01')")
    db.commit()


def _candidates_table(page_text):
    soup = BeautifulSoup(page_text, "html.parser")
    table = soup.find("table", id="candidates")
    assert table is not None
    return table


def test_candidates_page_has_no_indicator_disc_date_columns(client, db):
    _seed_candidate(db)
    page = client.get("/candidates")
    assert page.status_code == 200, page.text[:400]
    table = _candidates_table(page.text)
    headers = [th.get_text().strip()
               for th in table.select("thead th")]
    headers = [h for h in headers if h]
    for removed in REMOVED_HEADERS:
        assert removed not in headers, headers
    # 「PER（会社予想）」の明示と指標そのもの、配当予想の開示日は残る。
    assert headers == EXPECTED_HEADERS, headers
    sort_keys = [th.get("data-sort")
                 for th in table.select("thead th")]
    for removed in REMOVED_SORT_KEYS:
        assert removed not in sort_keys, sort_keys
    # 開示日の値も一覧には出ない（指標の値は出る）。
    for disc in REMOVED_DISC_DATES:
        assert disc not in page.text, disc
    assert "2026-05-01" not in page.text  # 配当予想の開示日も表から外した（#956）
    assert "42.50%" in page.text     # 自己資本比率
    assert "5.40%" in page.text      # ROE


def test_candidates_rows_have_no_indicator_disc_dates(client, db):
    _seed_candidate(db)
    rows = client.get("/candidates/rows")
    assert rows.status_code == 200, rows.text[:400]
    for disc in REMOVED_DISC_DATES:
        assert disc not in rows.text, disc
    assert "2026-05-01" not in rows.text
    assert "42.50%" in rows.text
    assert "5.40%" in rows.text
    # 行のセル数は見出し（操作列を含む）と一致する
    # （見出しだけ消してセルが残る形を防ぐ）。
    soup = BeautifulSoup(rows.text, "html.parser")
    cells = soup.select("tr td")
    assert len(cells) == len(EXPECTED_HEADERS), len(cells)


def test_candidates_page_help_does_not_claim_disc_dates_shown(
        client, db):
    _seed_candidate(db)
    page = client.get("/candidates")
    assert page.status_code == 200, page.text[:400]
    assert "根拠の開示日を併記します" not in page.text


def test_candidates_csv_has_no_indicator_disc_date_columns(client, db):
    _seed_candidate(db)
    response = client.get("/candidates/export.csv")
    assert response.status_code == 200, response.text[:400]
    text = response.content.decode("utf-8-sig")
    rows = list(csv.reader(io.StringIO(text, newline="")))
    header, body = rows[0], rows[1:]
    for removed in REMOVED_HEADERS:
        assert removed not in header, header
    assert header == EXPECTED_CSV_HEADERS, header
    assert len(body) == 1
    assert len(body[0]) == len(header), body[0]
    for disc in REMOVED_DISC_DATES:
        assert disc not in text, disc
    row = dict(zip(header, body[0]))
    assert row["配当予想の開示日"] == "2026-05-01"
    assert row["自己資本比率"] == "42.50%"
    assert row["ROE"] == "5.40%"


def test_stock_detail_still_shows_indicator_disc_dates(client, db):
    """ガード: 開示日は銘柄詳細で見られる形を残す。

    Issue #948 で旧「指標」の表は「年次推移」冒頭の直近の
    指標カードになり、項目ごとの開示日はカードに残る。
    """
    _seed_candidate(db)
    page = client.get("/stocks/9999")
    assert page.status_code == 200, page.text[:400]
    for label in ("時価総額", "自己資本比率", "PBR",
                  "PER（会社予想）", "ROE"):
        assert label in page.text, label
    for disc in REMOVED_DISC_DATES:
        assert disc in page.text, disc
