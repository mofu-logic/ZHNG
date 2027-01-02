"""購入候補画面の CSV エクスポート（ろじさん決定、2026-12-09）のテスト。

仕様（合意済み）:

1. 銘柄一覧の購入候補モード（/stocks/candidates）の表のツールバー行（.tbltoolbar）に
   「CSVエクスポート」ボタンが置かれる。ツールバー行の左端は
   従来どおり件数表示（span.fcount、id="cand-count"）とする。
   描画後の並び（ソートをクリア → CSVエクスポート → 列の表示を
   右端にまとめる、#1028）は E2E
   （tests_e2e/test_stock_list_toolbar_1028.py 等）で固定し、
   ここでは静的 HTML に件数とボタンがあることだけを見る。
2. ボタンをクリックすると、現在の絞り込み条件を適用した全件の CSV が
   ダウンロードされる。絞り込みは画面表示と同じサーバ側フィルタを
   共用する（/stocks/candidates/rows と同じ条件で同じ行集合になる）。
3. CSV の列は画面の表に表示している項目と揃える（操作列は除く）。
   CSV ヘッダーは、サーバ描画された表の thead の見出しと一致する。
4. 形式は UTF-8（BOM 付き）・CRLF。ダウンロード応答の
   Content-Disposition のファイル名は candidates-YYYYMMDD.csv で、
   日付は JST の当日とする。
5. 0 件のときはヘッダーのみを返す。カンマ・引用符・改行を含む値
   （判断メモ等）は CSV の規則どおりクォートされ、読み戻すと
   元の値と一致する。
6. インポート機能は作らない（対象外。本ファイルでも扱わない）。

仕様に無い点は発明せず、次の点はテスト側の契約として固定する
（テスト作成担当から実装担当への申し送り）:

- エクスポートのエンドポイントは GET /stocks/candidates/export.csv とする。
  クエリ条件は /stocks/candidates/rows と同じもの（reached / benefit /
  policy / priority / yield_min / yield_max / per_min / per_max /
  pbr_min / pbr_max / equity_min / equity_max、およびソートの
  sort / dir）を受け付ける。画面のボタンはこのエンドポイントへ
  遷移・送信する形で結線し、描画 HTML からそのパスが辿れること。
- CSV のセルの値の細かな整形（桁区切り・% 記号・符号の有無など）は
  固定しない。数値列は、整形を取り除いて数値として読み戻したときに
  元データと一致することまでを確認する。前日比は増減額か増減率の
  少なくとも一方が読み取れることとする。値が無い項目は空欄でも
  画面表示どおりの「―」でもよい。
- 時刻の固定は tests/test_orders_order_date_default.py の流儀に倣い、
  購入候補まわりの経路上のモジュール群の datetime / date をまとめて
  差し替える（raising=False で、実装側が後から参照を足しても効く
  ようにする）。固定時刻は 2026-12-09 00:30 JST で、UTC では
  2026-12-08 になるため、JST 当日であることも検証できる。
  実時刻には依存しない。

Red の見込み（実装前の現行コード）:

- /candidates には CSVエクスポートボタンが無く、
  GET /stocks/candidates/export.csv は 404 になるため、各テストは
  セットアップのエラーではなく仕様未達として失敗する。
"""
import csv
import importlib
import io
import re
from datetime import date, datetime

from bs4 import BeautifulSoup

from app.config import JST

EXPORT_PATH = "/stocks/candidates/export.csv"

FROZEN_MOMENT = datetime(2026, 12, 9, 0, 30, tzinfo=JST)
EXPECTED_FILENAME = "candidates-20261209.csv"

# code, name, benefit, close, prev, div, yield, per, pbr, equity,
# policy, priority, memo, target, judgment, added_seq
_ROWS = [
    ("4001", "ガンマ", "あり", 1000, 900, 40, 4.0, 10, 1.0, 50,
     "配当", "A", "メモ,カンマ", 1200, "2026-02-01", 2),
    ("4002", "アルファ", "なし", 2000, 2100, 0, 0, 20, 2.0, 30,
     "値上り", "B", "通常メモ", 1500, "2026-01-15", 4),
    ("4003", "ベータ", "あり", 1500, 1500, 40, 2.67, 15, 1.5, 40,
     "優待", "C", None, None, None, 1),
    ("4004", "デルタ,商事", None, None, None, None, None, None, None,
     None, None, None, "彼は\"様子見\"と言った\n次回確認,必須",
     400, "2026-03-01", 5),
]

INITIAL_ORDER = ["4003", "4001", "4002", "4004"]

TRICKY_MEMO = "彼は\"様子見\"と言った\n次回確認,必須"


def _freeze_candidate_clocks(monkeypatch):
    """購入候補まわりの経路上のモジュールの datetime / date を固定する。"""

    class FrozenDateTime(datetime):
        @classmethod
        def now(cls, tz=None):
            if tz is None:
                return FROZEN_MOMENT.replace(tzinfo=None)
            return FROZEN_MOMENT.astimezone(tz)

        @classmethod
        def today(cls):
            return FROZEN_MOMENT.replace(tzinfo=None)

    class FrozenDate(date):
        @classmethod
        def today(cls):
            return FROZEN_MOMENT.date()

    module_names = [
        "app.routes.pages.candidates",
        "app.routes.pages.candidates_export",
        "app.routes.pages.candidates_csv",
        "app.routes.pages.common",
        "app.routes.pages",
        "app.main",
        "app.services",
        "app.templating",
        "app.config",
        "app.core.candidates",
        "app.core.candidates_export",
        "app.core.candidates_csv",
    ]
    for name in module_names:
        try:
            module = importlib.import_module(name)
        except ImportError:
            continue
        monkeypatch.setattr(module, "datetime", FrozenDateTime,
                            raising=False)
        monkeypatch.setattr(module, "date", FrozenDate, raising=False)


def _seed(db, codes=None):
    for (code, name, benefit, close, prev, div, yld, per, pbr, eq,
         policy, priority, memo, target, judgment, seq) in _ROWS:
        if codes is not None and code not in codes:
            continue
        db.execute(
            "INSERT INTO stocks(code, name, market)"
            " VALUES (%s, %s, '東証')",
            (code, name),
        )
        db.execute(
            "INSERT INTO candidates(code, added_at, priority) VALUES"
            " (%s, '2026-01-01 10:00:00+09'::timestamptz"
            " + (%s || ' days')::interval, %s)",
            (code, seq, priority),
        )
        db.execute(
            "INSERT INTO stock_judgments(code, policy, memo,"
            " target_price, judgment_updated_on)"
            " VALUES (%s, %s, %s, %s, %s)",
            (code, policy, memo, target, judgment),
        )
        if benefit is not None:
            db.execute(
                "INSERT INTO benefits(code, benefit_status)"
                " VALUES (%s, %s)",
                (code, benefit),
            )
        if close is not None:
            db.execute(
                "INSERT INTO daily_snapshots(code, snap_date,"
                " close_price, prev_close, dividend_forecast,"
                " dividend_yield, per, pbr, equity_ratio) VALUES"
                " (%s, '2026-04-01', %s, %s, %s, %s, %s, %s, %s)",
                (code, close, prev, div, yld, per, pbr, eq),
            )
        else:
            # 終値だけあるスナップショット（指標なし）が現在値になる。
            db.execute(
                "INSERT INTO daily_snapshots(code, snap_date, close_price)"
                " VALUES (%s, '2026-04-01', 500)",
                (code,),
            )
    db.commit()


# CSVの列は表示列の品ぞろえ（操作列除く、#1015）。旧CSVの
# 表外列（1株配当・配当予想の開示日）は含めない。優待の
# 詳細列は初期表示に入っていないため含めない。
CSV_HEADERS = [
    "銘柄コード", "銘柄名", "優待", "現在値", "前日比",
    "配当利回り",
    "PER（会社予想）", "PBR", "自己資本比率", "ROE",
    "方針", "優先度", "メモ", "希望購入価格", "判断更新日",
]


def _table_headers(client):
    """サーバ描画された購入候補の表の見出し。"""
    page = client.get("/candidates")
    assert page.status_code == 200, page.text[:400]
    soup = BeautifulSoup(page.text, "html.parser")
    table = soup.find("table", id="candidates")
    assert table is not None
    headers = [th.get_text().strip() for th in table.select("thead th")]
    return [h for h in headers if h]


def _export(client, **params):
    r = client.get(EXPORT_PATH, params=params)
    assert r.status_code == 200, (
        f"GET {EXPORT_PATH} -> {r.status_code}: {r.text[:400]}"
    )
    return r


def _parse(r):
    """BOM 付き UTF-8 の CSV 応答を rows（list of list）にする。"""
    assert r.content.startswith(b"\xef\xbb\xbf"), "BOM が付いていません"
    text = r.content.decode("utf-8-sig")
    return list(csv.reader(io.StringIO(text, newline="")))


def _rows_by_code(r):
    rows = _parse(r)
    header, body = rows[0], rows[1:]
    by_code = {}
    for row in body:
        assert len(row) == len(header), row
        by_code[row[header.index("銘柄コード")]] = dict(zip(header, row))
    return header, by_code


def _numbers(text):
    return [float(x) for x in re.findall(r"[-+]?\d+(?:\.\d+)?", text or "")]


def _num(cell):
    nums = _numbers((cell or "").replace(",", ""))
    assert nums, f"数値が読み取れません: {cell!r}"
    return nums[0]


def _fragment_codes(client, **params):
    r = client.get("/stocks/candidates/rows", params=params)
    assert r.status_code == 200, r.text[:400]
    return re.findall(r"quote/(\d{4})", r.text)


# ------------------------------------------------------------ ボタン配置


def test_export_button_is_in_toolbar_after_count(client, db):
    _seed(db)
    page = client.get("/candidates")
    assert page.status_code == 200, page.text[:400]
    soup = BeautifulSoup(page.text, "html.parser")
    toolbars = soup.find_all("div", class_="tbltoolbar")
    assert len(toolbars) == 1
    toolbar = toolbars[0]
    children = [c for c in toolbar.children if getattr(c, "name", None)]
    assert children, "ツールバー行に要素がありません"
    # 左端は従来どおり件数表示。
    first = children[0]
    assert first.name == "span" and first.get("id") == "cand-count", first
    assert "fcount" in (first.get("class") or [])
    # 件数表示の後ろに CSVエクスポートボタンがある
    # （描画後の右端は「列の表示」で、並びは E2E で固定する）。
    export = [c for c in children[1:]
              if c.get_text().strip() == "CSVエクスポート"]
    assert len(export) == 1, [c.get_text().strip() for c in children]
    assert export[0].name in ("button", "a"), export[0].name
    # ボタンの結線先（エクスポートのエンドポイント）が辿れること。
    assert EXPORT_PATH in page.text


# ------------------------------------------------------------ 応答の形式


def test_export_response_format_and_filename(client, db, monkeypatch):
    _freeze_candidate_clocks(monkeypatch)
    _seed(db, codes={"4002"})
    r = _export(client)
    assert "text/csv" in r.headers.get("content-type", "")
    disposition = r.headers.get("content-disposition", "")
    assert "attachment" in disposition, disposition
    assert EXPECTED_FILENAME in disposition, disposition
    # BOM 付き UTF-8 で、改行は CRLF のみ（素の LF / CR が無い）。
    assert r.content.startswith(b"\xef\xbb\xbf")
    body = r.content[len(b"\xef\xbb\xbf"):]
    assert b"\r\n" in body
    stripped = body.replace(b"\r\n", b"")
    assert b"\n" not in stripped and b"\r" not in stripped


def test_export_headers_match_table_columns(client, db):
    _seed(db)
    r = _export(client)
    rows = _parse(r)
    assert rows, "CSV が空です"
    assert rows[0] == CSV_HEADERS
    assert "1株配当（会社予想）" not in _table_headers(client)


# ------------------------------------------------------------ 行と絞り込み


def test_export_returns_all_rows_with_table_values(client, db):
    _seed(db)
    r = _export(client)
    header, by_code = _rows_by_code(r)
    # 条件なしでは全件が、画面の初期順（登録順）で返る。
    rows = _parse(r)
    assert [row[header.index("銘柄コード")] for row in rows[1:]] \
        == INITIAL_ORDER
    row = by_code["4001"]
    assert row["銘柄名"] == "ガンマ"
    assert row["優待"] == "あり"
    assert _num(row["現在値"]) == 1000
    # 前日比は増減額（+100）か増減率（+11.11%）の少なくとも一方を含む。
    change_numbers = _numbers(row["前日比"].replace(",", ""))
    assert any(abs(n - 100.0) < 0.01 or abs(n - 11.11) < 0.01
               for n in change_numbers), row["前日比"]
    assert _num(row["配当利回り"]) == 4.0
    assert _num(row["PER（会社予想）"]) == 10
    assert _num(row["PBR"]) == 1.0
    assert _num(row["自己資本比率"]) == 50
    assert row["方針"] == "配当"
    assert row["優先度"] == "A"
    assert row["メモ"] == "メモ,カンマ"
    assert _num(row["希望購入価格"]) == 1200
    assert row["判断更新日"] == "2026-02-01"
    # 値が無い項目は空欄か「―」（実装の選択を許す）。
    row3 = by_code["4003"]
    assert row3["希望購入価格"] in ("", "―")
    assert row3["判断更新日"] in ("", "―")
    # 優待の行が無い銘柄は画面表示どおり「未設定」。
    assert by_code["4004"]["優待"] == "未設定"
    assert _num(by_code["4004"]["現在値"]) == 500


def test_export_applies_policy_and_priority_filters(client, db):
    _seed(db)
    header, by_code = _rows_by_code(_export(client, policy="配当"))
    assert list(by_code) == ["4001"]
    header, by_code = _rows_by_code(_export(client, priority="B"))
    assert list(by_code) == ["4002"]
    header, by_code = _rows_by_code(
        _export(client, policy="優待", priority="C"))
    assert list(by_code) == ["4003"]
    # 条件に合う行が無ければヘッダーのみ。
    rows = _parse(_export(client, policy="配当", priority="B"))
    assert rows == [CSV_HEADERS]


def test_export_applies_reached_benefit_and_metric_filters(client, db):
    _seed(db)
    cases = [
        # 4001 のみ到達（現在値1000 <= 希望1200）。
        (dict(reached="1"), ["4001"]),
        (dict(benefit="1"), ["4003", "4001"]),
        (dict(yield_min="3"), ["4001"]),
        (dict(yield_min="1", yield_max="3"), ["4003"]),
        (dict(per_min="12", per_max="18"), ["4003"]),
        (dict(pbr_max="1.2"), ["4001"]),
        (dict(equity_min="45"), ["4001"]),
    ]
    for params, expected in cases:
        header, by_code = _rows_by_code(_export(client, **params))
        assert list(by_code) == expected, params
        # 画面表示（/stocks/candidates/rows）と同じ行集合・同じ順序であること
        # （サーバ側フィルタの共用の担保）。
        assert list(by_code) == _fragment_codes(client, **params), params


def test_export_applies_sort(client, db):
    _seed(db)
    r = _export(client, sort="code", dir="desc")
    rows = _parse(r)
    header = rows[0]
    assert [row[header.index("銘柄コード")] for row in rows[1:]] == [
        "4004", "4003", "4002", "4001"]
    assert _fragment_codes(client, sort="code", dir="desc") == [
        "4004", "4003", "4002", "4001"]


# ------------------------------------------------------------ 端のケース


def test_export_empty_returns_only_header(client, db):
    r = _export(client)
    header = CSV_HEADERS
    assert _parse(r) == [header]
    expected = b"\xef\xbb\xbf" + (",".join(header) + "\r\n").encode("utf-8")
    assert r.content == expected


def test_export_quotes_values_with_comma_quote_and_newline(client, db):
    _seed(db, codes={"4004"})
    r = _export(client)
    header, by_code = _rows_by_code(r)
    row = by_code["4004"]
    # 読み戻すと元の値と一致する（カンマ・引用符・改行を含む値）。
    assert row["銘柄名"] == "デルタ,商事"
    assert row["メモ"] == TRICKY_MEMO
    # 生の CSV では引用符が二重化されてクォートされている。
    text = r.content.decode("utf-8-sig")
    assert '""様子見""' in text
