"""Issue #502: 株式相場表の取り込み（東証フォルダ監視＋他3市場クロール）。

仕様（Issue #502 コメント 2026-12-18）:
- 東証PDFは自動取得しない。PC側PowerShellが判定してscpし、サーバーは
  専用フォルダ監視で取り込む。名証・福証・札証は日報PDFを1日1回程度
  クロールする。
- 取り込みは全件、保存は部分更新（配当予想・PER等を消さない）、冪等。
- 売買なしは前日終値引き継ぎ、午後なし・午前約定ありは午前終値。
  最終気配は終値にしない。
- 失敗はサマリー画面に全市場統一形式で表示する。
- テキスト化は pdftotext -layout（MarkItDownは福証・札証で列・行の
  欠落があったため不採用）。変換はフェイクに差し替える。

実時刻・実ネットワークには依存しない。
"""
from contextlib import contextmanager
from datetime import date, datetime

import pytest

from app.config import JST
from app.quotations import parse as qparse
from app.quotations import service as qsvc
from app.quotations import store as qstore
from conftest import seed_settings, seed_stock_holding

TSE_TEXT = """2026年12月16日(水曜日) 1-1
株 式 相 場 表
Stock Quotations
立 会 市 場 普 通 取 引
1301 100極洋 4,600.00 4,610.00 4,570.00 4,605.00 4,615.00 4,615.00 4,570.00 4,570.00 － -35.00 4,591.3351 38.2 175,389
KYOKUYOCO.,LTD.
9225 100Ｇ－ブリッジ 880.00 880.00 854.00 854.00 － － － － ｶ855.00 -26.00 871.5556 1.8 1,568.800
4972 # 100綜研化学 6,310.00 6,310.00 5,440.00 5,950.00 6,010.00 6,080.00 5,660.00 5,700.00 － － 5,861.9130 429.7 2,518,864
1788 100三東工業 － － － － － － － － － － － － －
| 1445 | 100Ｐ－ひかりＨＤ |     |              | －   | －   | －   | －   | －   | －   | －   |     | －   | －   | －   | －   | －   | －   |
2026年12月16日(水曜日) 2-1
1301 100極洋 9,999.00 9,999.00 9,999.00 9,999.00 － － － － － 0.00 9,999.0000 1.0 9,999
"""

FSE_TEXT = """福岡証券取引所
Exchange Daily Report
2026年12月17日(木曜日)
Stock Quotations
1771 100日本乾溜 840 847 839 847 846 850 846 850 - 0 - 842.9028 7,200 6,068.900
5953 100昭和鉄 6,700 6,700 6,700 6,700 - - - - - - - 6,700.0000 200 1,340
| 1999 | 100サイタHD |     | -   |     | - - |     | - - | -   | -   | -   | ｳ3,570 | -   | (26.12.15) |     | -   | -   |     | -   |
"""

NSE_TEXT = """立会取引 株券 名古屋証券取引所日報 2026年12月17日 （木曜日）
コード 銘 柄 名 始 値 高 値 安 値 終 値 前日比 最終気配 売買高 コード 銘 柄 名 始 値 高 値 安 値 終 値 前日比 最終気配 売買高
17660 ●東建コーポ ｹ 13190 66230 ●愛知電 7300 7330 7250 7330 +90 8.7
94280 ●クロップス 1383 76750 ○セントラルフォレスト 2770 2770 2770 2770 0.2
47600 ○アルファ 1135 1135 1100 1100 -35 ｹ 1123 1.2 391A0 ○山忠 2443 2451 2441 2445 -2 0.8
91700 ○成友興業 953 953 920 923 +15 2.4 15530 B●ＭＸＳ東海 5267 5276 5261 5261 +42 § 250
株券5/5ページ
17660 ●東建コーポ 1 1 1 1 +0 1.0
N-NET取引（単一銘柄取引、終値取引）1/1ページ
"""


def _by_code(rows):
    return {r.code: r for r in rows}


# ---------------------------------------------------------------- parse

def test_parse_tse_rows_and_section_cut():
    snap_date, rows = qparse.parse_quotations("東証", TSE_TEXT)
    assert snap_date == date(2026, 12, 16)
    by = _by_code(rows)
    assert set(by) == {"1301", "9225", "4972", "1788", "1445"}
    r = by["1301"]
    assert (r.open, r.high, r.low, r.close) == (4600, 4615, 4570, 4570)
    assert r.prev_close == 4605  # 終値 - 前日比
    assert r.volume == 38200  # 千株 -> 株
    assert r.traded is True
    # 午後なし・午前約定ありは午前終値。最終気配は使わない
    r = by["9225"]
    assert r.close == 854
    assert r.prev_close == 880
    # 前日比が「－」なら前日終値は導出しない
    assert by["4972"].prev_close is None
    # 売買なし（通常行・表形式行とも）
    for code in ("1788", "1445"):
        assert by[code].traded is False
        assert by[code].close is None
        assert by[code].volume == 0


def test_parse_fse_extra_column_and_shares_volume():
    snap_date, rows = qparse.parse_quotations("福証", FSE_TEXT)
    assert snap_date == date(2026, 12, 17)
    by = _by_code(rows)
    assert set(by) == {"1771", "5953", "1999"}
    assert by["1771"].close == 850
    assert by["1771"].prev_close == 850
    assert by["1771"].volume == 7200  # 株単位のまま
    # 午後なしは午前終値
    assert by["5953"].close == 6700
    assert by["1999"].traded is False


def test_parse_sse_same_shape_as_fse():
    text = FSE_TEXT.replace("福岡証券取引所", "札幌証券取引所")
    snap_date, rows = qparse.parse_quotations("札証", text)
    assert snap_date == date(2026, 12, 17)
    assert _by_code(rows)["1771"].close == 850


def test_parse_nagoya_two_columns_and_code_normalization():
    snap_date, rows = qparse.parse_quotations("名証", NSE_TEXT)
    assert snap_date == date(2026, 12, 17)
    by = _by_code(rows)
    assert set(by) == {
        "1766", "6623", "9428", "7675", "4760", "391A", "9170", "1553",
    }
    # ｹ付き・単独価格とも最終気配のみ＝売買なし
    assert by["1766"].traded is False
    assert by["9428"].traded is False
    r = by["6623"]
    assert (r.open, r.high, r.low, r.close) == (7300, 7330, 7250, 7330)
    assert r.prev_close == 7240
    assert r.volume == 8700
    # 前日比が空欄（0）の行
    assert by["7675"].close == 2770
    assert by["7675"].prev_close == 2770
    # 最終気配付きでも終値は約定の終値
    assert by["4760"].close == 1100
    assert by["4760"].prev_close == 1135
    # § は1株単位
    assert by["1553"].volume == 250


def test_parse_nagoya_no_trade_with_section_mark_528():
    # Issue #528: 名証2026-12-18分実ファイルの15530行。四本値・前日比は
    # 空欄で、最終気配5261の後ろの売買高欄に§だけが残り数量は空欄。
    # §は表頭の注記「売買高欄 §＝１株単位」のとおり数量の単位記号で
    # 価格や区分ではないため、保持・表示はせず売買なしとして取り込む
    # （最終気配は終値にしない。約定時は§付き数量を株単位で読む既存形）。
    text = (
        "立会取引 株券 名古屋証券取引所日報 2026年12月18日 （金曜日）\n"
        "コード 銘 柄 名 始 値 高 値 安 値 終 値 前日比 最終気配 売買高\n"
        "【証券投資信託受益証券】\n"
        "15530 B●ＭＸＳ東海 5261 §\n"
        "株券4/5ページ\n"
    )
    snap_date, rows = qparse.parse_quotations("名証", text)
    assert snap_date == date(2026, 12, 18)
    assert [r.code for r in rows] == ["1553"]
    r = rows[0]
    assert r.traded is False
    assert (r.open, r.high, r.low, r.close, r.prev_close) == (
        None, None, None, None, None)
    assert r.volume == 0
    assert r.short_name == "ＭＸＳ東海"
    assert r.category == "証券投資信託受益証券"


@pytest.mark.parametrize("mark", ["ｳ", "ｶ"])
def test_parse_nagoya_final_quote_sell_buy_marks_862(mark):
    # Issue #862: 名証2026-12-29分で最終気配欄に「ｳ」（売り気配）が
    # 現れ、記号として「ｹ」しか想定していなかったためファイル全体が
    # 取り込めなかった。「ｶ」（買い気配）も含め「ｹ」と同扱いにする
    # （東証・福証・札証側の扱いにそろえる）。約定行では最終気配を
    # 終値にせず売買高まで読み、売買なし行（記号＋価格だけ）は
    # 売買なしとして読む。記号と価格がくっついた形は名証では
    # 未実証のため対象外。
    text = (
        "立会取引 株券 名古屋証券取引所日報 2026年12月29日 （火曜日）\n"
        "コード 銘 柄 名 始 値 高 値 安 値 終 値 前日比 最終気配 売買高\n"
        f"11110 ●テスト甲 312 316 312 316 +18 {mark} 312 0.5\n"
        f"22220 ●テスト乙 {mark} 450\n"
        "株券1/1ページ\n"
    )
    snap_date, rows = qparse.parse_quotations("名証", text)
    assert snap_date == date(2026, 12, 29)
    by = _by_code(rows)
    assert set(by) == {"1111", "2222"}
    r = by["1111"]
    assert (r.open, r.high, r.low, r.close) == (312, 316, 312, 316)
    assert r.prev_close == 298
    assert r.volume == 500  # 千株 -> 株
    assert r.traded is True
    assert r.short_name == "テスト甲"
    r = by["2222"]
    assert r.traded is False
    assert (r.open, r.high, r.low, r.close, r.prev_close) == (
        None, None, None, None, None)
    assert r.volume == 0
    assert r.short_name == "テスト乙"


@pytest.mark.parametrize("mark", ["ｹ", "ｳ", "ｶ"])
def test_parse_nagoya_no_trade_final_quote_mark_with_section_862(mark):
    # Issue #862 追加範囲: 売買なし行で最終気配記号＋価格＋§ が
    # 両方付く形。§はETF等の1株単位銘柄の売買高欄に残る記号で
    # （#528）、記号と重なると現行は行形式エラーでファイル全体が
    # 落ちる。§も最終気配も保持せず、売買なしとして読む。
    text = (
        "立会取引 株券 名古屋証券取引所日報 2026年12月29日 （火曜日）\n"
        "コード 銘 柄 名 始 値 高 値 安 値 終 値 前日比 最終気配 売買高\n"
        "【証券投資信託受益証券】\n"
        f"33330 B●テスト丙 {mark} 5261 §\n"
        "株券1/1ページ\n"
    )
    snap_date, rows = qparse.parse_quotations("名証", text)
    assert snap_date == date(2026, 12, 29)
    assert [r.code for r in rows] == ["3333"]
    r = rows[0]
    assert r.traded is False
    assert (r.open, r.high, r.low, r.close, r.prev_close) == (
        None, None, None, None, None)
    assert r.volume == 0
    assert r.short_name == "テスト丙"
    assert r.category == "証券投資信託受益証券"


def test_parse_tse_layout_text_indented_and_section_header():
    # pdftotext -layout の実形式: 行頭空白、ページ番号「2- 1」
    text = (
        "  2026年12月16日(水曜日)                              1- 1\n"
        "Stock Quotations\n"
        "1301          100 極洋  4,600.00 4,610.00 4,570.00 4,605.00"
        " 4,615.00 4,615.00 4,570.00 4,570.00 － -35.00"
        " 4,591.3351 38.2 175,389\n"
        "  2026年12月16日(水曜日)                              2- 1\n"
        "1301          100 極洋  9,999.00 9,999.00 9,999.00 9,999.00"
        " － － － － － 0.00 9,999.0000 1.0 9,999\n"
    )
    snap_date, rows = qparse.parse_quotations("東証", text)
    assert snap_date == date(2026, 12, 16)
    assert [r.code for r in rows] == ["1301"]
    assert rows[0].close == 4570


def test_default_convert_uses_pdftotext_layout(monkeypatch):
    calls = {}

    class FakeResult:
        returncode = 0
        stdout = "変換結果".encode()

    def fake_run(args, **kwargs):
        calls["args"] = args
        calls["input"] = kwargs["input"]
        return FakeResult()

    monkeypatch.setattr(qsvc.subprocess, "run", fake_run)
    assert qsvc._default_convert(b"%PDF-x") == "変換結果"
    assert calls["args"] == ["pdftotext", "-layout", "-", "-"]
    assert calls["input"] == b"%PDF-x"


@pytest.mark.property
def test_parse_tse_prev_close_property():
    # 前日終値は「終値－前日比」で導出される（純粋関数の性質）
    from hypothesis import given, strategies as st

    @given(
        close=st.integers(min_value=100, max_value=100000),
        net=st.integers(min_value=-99, max_value=99),
    )
    def check(close, net):
        text = (
            "2026年12月16日(水曜日) 1-1\nStock Quotations\n"
            f"1301 100極洋 {close} {close} {close} {close}"
            f" {close} {close} {close} {close} － {net}"
            " 1000.0000 1.0 100\n"
        )
        _, rows = qparse.parse_quotations("東証", text)
        assert rows[0].close == close
        assert rows[0].prev_close == close - net

    check()


def test_parse_rejects_unknown_market_and_empty():
    with pytest.raises(ValueError):
        qparse.parse_quotations("東証", "日付も行もない")
    with pytest.raises(ValueError):
        qparse.parse_quotations("未知", TSE_TEXT)


# ---------------------------------------------------------------- store

def _seed_snapshot(db, code, snap_date, **cols):
    names = ", ".join(cols)
    marks = ", ".join(["%s"] * len(cols))
    db.execute(
        f"INSERT INTO daily_snapshots(code, snap_date, {names})"
        f" VALUES (%s, %s, {marks})",
        (code, snap_date, *cols.values()),
    )
    db.commit()


def test_store_partial_update_preserves_dividend_and_per(db):
    seed_stock_holding(db, code="1301", name="極洋", price=None)
    _seed_snapshot(
        db, "1301", date(2026, 12, 16),
        close_price=1, dividend_forecast=50, per=12.5,
        dividend_yield=1.1, market_cap_m=999,
    )
    _seed_snapshot(db, "1788", date(2026, 12, 15), close_price=321)
    _, rows = qparse.parse_quotations("東証", TSE_TEXT)
    counts = qstore.store_rows(db, "東証", date(2026, 12, 16), rows)
    db.commit()
    assert counts["row_count"] == 5
    assert counts["no_trade_count"] == 2
    row = db.execute(
        "SELECT * FROM daily_snapshots WHERE code='1301'"
        " AND snap_date='2026-12-16'"
    ).fetchone()
    assert float(row["close_price"]) == 4570
    assert float(row["dividend_forecast"]) == 50
    assert float(row["per"]) == 12.5
    assert float(row["market_cap_m"]) == 999
    # 売買なしは前日終値を引き継ぐ
    row = db.execute(
        "SELECT * FROM daily_snapshots WHERE code='1788'"
        " AND snap_date='2026-12-16'"
    ).fetchone()
    assert float(row["close_price"]) == 321
    assert float(row["prev_close"]) == 321
    # 前日データが無い売買なしは終値なしのまま（捏造しない）
    row = db.execute(
        "SELECT * FROM daily_snapshots WHERE code='1445'"
        " AND snap_date='2026-12-16'"
    ).fetchone()
    assert row["close_price"] is None


def test_store_idempotent_snapshots_are_the_only_price_store(db):
    seed_stock_holding(db, code="1301", name="極洋", price=None)
    _, rows = qparse.parse_quotations("東証", TSE_TEXT)
    qstore.store_rows(db, "東証", date(2026, 12, 16), rows)
    db.commit()
    qstore.store_rows(db, "東証", date(2026, 12, 16), rows)
    db.commit()
    # 現在値は daily_snapshots の終値だけが正（#441）。登録銘柄も
    # 未登録銘柄も同じスナップショットに入り、2回取り込んでも
    # 行は増えない。
    snaps = db.execute(
        "SELECT code, close_price FROM daily_snapshots"
        " WHERE snap_date='2026-12-16' ORDER BY code"
    ).fetchall()
    assert len(snaps) == 5
    by_code = {s["code"]: s["close_price"] for s in snaps}
    assert float(by_code["1301"]) == 4570


def test_store_other_market_does_not_overwrite_tse_close(db):
    # 重複上場: 東証分が既にある銘柄は名証分で上書きしない。
    # 名証だけの銘柄は補完する。登録市場の一致する銘柄は上書きする
    seed_stock_holding(db, code="6623", name="愛知電", market="東証",
                       price=None)
    seed_stock_holding(db, code="1771", name="日本乾溜", market="福証",
                       price=None)
    _seed_snapshot(db, "6623", date(2026, 12, 17), close_price=7000)
    _seed_snapshot(db, "1771", date(2026, 12, 17), close_price=800)
    _, rows = qparse.parse_quotations("名証", NSE_TEXT)
    qstore.store_rows(db, "名証", date(2026, 12, 17), rows)
    db.commit()
    row = db.execute(
        "SELECT close_price FROM daily_snapshots WHERE code='6623'"
        " AND snap_date='2026-12-17'").fetchone()
    assert float(row["close_price"]) == 7000  # 東証分を保持
    row = db.execute(
        "SELECT close_price FROM daily_snapshots WHERE code='391A'"
        " AND snap_date='2026-12-17'").fetchone()
    assert float(row["close_price"]) == 2445  # 名証分で補完
    _, rows = qparse.parse_quotations("福証", FSE_TEXT)
    qstore.store_rows(db, "福証", date(2026, 12, 17), rows)
    db.commit()
    row = db.execute(
        "SELECT close_price FROM daily_snapshots WHERE code='1771'"
        " AND snap_date='2026-12-17'").fetchone()
    assert float(row["close_price"]) == 850  # 登録市場と一致するので更新


# ---------------------------------------------------------------- import

def _fake_convert(text):
    return lambda content: text


def test_import_pdf_records_success_and_skips_same_hash(db):
    pdf = b"%PDF-1.5 fake Pentaho Reporting Engine"
    result = qsvc.import_pdf_bytes(
        db, "東証", pdf, source="stq_20261216.pdf",
        expected_date=date(2026, 12, 16), convert=_fake_convert(TSE_TEXT),
    )
    assert result["status"] == "success"
    assert result["row_count"] == 5
    again = qsvc.import_pdf_bytes(
        db, "東証", pdf, source="stq_20261216.pdf",
        expected_date=date(2026, 12, 16), convert=_fake_convert(TSE_TEXT),
    )
    assert again["status"] == "skipped"
    rows = db.execute("SELECT * FROM quotation_imports").fetchall()
    assert len(rows) == 1
    assert rows[0]["market"] == "東証"
    assert rows[0]["status"] == "success"


def test_import_pdf_failure_is_recorded_not_raised(db):
    def boom(content):
        raise RuntimeError("converter down")

    result = qsvc.import_pdf_bytes(
        db, "福証", b"%PDF-1.5 x", source="https://example.invalid/x.pdf",
        expected_date=date(2026, 12, 17), convert=boom,
    )
    assert result["status"] == "failed"
    row = db.execute("SELECT * FROM quotation_imports").fetchone()
    assert row["status"] == "failed"
    assert "converter down" in row["error"]


def test_import_pdf_date_mismatch_fails(db):
    result = qsvc.import_pdf_bytes(
        db, "東証", b"%PDF-1.5 Pentaho Reporting Engine",
        source="stq_20261215.pdf", expected_date=date(2026, 12, 15),
        convert=_fake_convert(TSE_TEXT),
    )
    assert result["status"] == "failed"
    assert "日付" in result["error"]


@contextmanager
def _db_ctx(conn):
    yield conn


def test_scan_inbox_moves_processed_and_failed(db, tmp_path):
    inbox = tmp_path / "inbox"
    inbox.mkdir()
    good = inbox / "stq_20261216.pdf"
    good.write_bytes(b"%PDF-1.5 Pentaho Reporting Engine good")
    bad = inbox / "stq_20261215.pdf"
    bad.write_bytes(b"%PDF-1.5 something else")
    other = inbox / "memo.pdf"
    other.write_bytes(b"%PDF-1.5 Pentaho Reporting Engine")
    results = qsvc.scan_inbox(
        lambda: _db_ctx(db), inbox, convert=_fake_convert(TSE_TEXT),
        stable_seconds=0,
    )
    by_source = {r["source"]: r["status"] for r in results}
    assert by_source == {
        "stq_20261216.pdf": "success",
        "stq_20261215.pdf": "failed",
    }
    assert (inbox / "processed" / "stq_20261216.pdf").exists()
    assert (inbox / "failed" / "stq_20261215.pdf").exists()
    assert other.exists()  # 対象外ファイルは触らない


# ---------------------------------------------------------------- crawl

def test_quotation_urls():
    d = date(2026, 12, 17)
    assert qsvc.quotation_url("名証", d).endswith("/20261217.pdf")
    assert qsvc.quotation_url("福証", d).endswith("/20261217daily.pdf")
    assert qsvc.quotation_url("札証", d).endswith(
        "/2026/12/20261217_daily_report.pdf")
    with pytest.raises(ValueError):
        qsvc.quotation_url("東証", d)


def test_crawl_due_once_per_day_and_retry_next_business_day(db):
    # 2026-12-18(金) 09:05 JST: 前取引日 12/17 分を各市場1回
    now = datetime(2026, 12, 18, 9, 5, tzinfo=JST)
    fetched = []

    def fetch(url):
        fetched.append(url)
        if "fse.or.jp" in url and "20261217" in url:
            raise RuntimeError("HTTP 404")
        return url.encode()

    def convert(content):
        url = content.decode()
        if "nse.or.jp" in url:
            text = NSE_TEXT
        elif "sse.or.jp" in url:
            text = FSE_TEXT.replace("福岡証券取引所", "札幌証券取引所")
        else:
            text = FSE_TEXT
        if "20261218" in url:
            text = text.replace("2026年12月17日", "2026年12月18日")
        return text

    results = qsvc.crawl_due(
        lambda: _db_ctx(db), now, fetch_pdf=fetch, convert=convert)
    assert sorted(r["market"] for r in results) == ["名証", "札証", "福証"]
    assert len(fetched) == 3
    # 試行記録の created_at はDBの既定値（実時刻）で入るため、
    # テスト内の時刻に固定する。実日付が翌日以降になると
    # 「今日はもう試行した」判定に掛かり、再試行が対象から外れる
    db.execute(
        "UPDATE quotation_imports SET created_at = %s", (now,))
    db.commit()
    # 同じ日にもう一度呼んでも取得しない（1日1回）
    again = qsvc.crawl_due(
        lambda: _db_ctx(db), now, fetch_pdf=fetch, convert=convert)
    assert again == []
    assert len(fetched) == 3
    # 土日（12/19・12/20）は自動取得しない（Issue #610）
    for day in (19, 20):
        weekend = qsvc.crawl_due(
            lambda: _db_ctx(db),
            datetime(2026, 12, day, 9, 5, tzinfo=JST),
            fetch_pdf=fetch, convert=convert)
        assert weekend == []
    assert len(fetched) == 3
    # 次の営業日（12/21月曜）の朝に、前取引日12/18分を各市場1回＋
    # 失敗した福証12/17分の再試行。成功済みの日付は再取得しない
    nxt = datetime(2026, 12, 21, 9, 5, tzinfo=JST)
    results = qsvc.crawl_due(
        lambda: _db_ctx(db), nxt, fetch_pdf=fetch, convert=convert)
    got = sorted((r["market"], str(r["snap_date"])) for r in results)
    assert got == [
        ("名証", "2026-12-18"),
        ("札証", "2026-12-18"),
        ("福証", "2026-12-17"),
        ("福証", "2026-12-18"),
    ]


def test_crawl_not_due_before_morning(db):
    now = datetime(2026, 12, 18, 8, 0, tzinfo=JST)
    results = qsvc.crawl_due(
        lambda: _db_ctx(db), now,
        fetch_pdf=lambda url: b"%PDF-", convert=_fake_convert(NSE_TEXT))
    assert results == []


def test_parse_error_branches():
    # 日付なし
    with pytest.raises(ValueError):
        qparse.parse_quotations("東証", "Stock Quotations\n1301 x")
    # 四本値が部分的に欠けた行
    with pytest.raises(ValueError):
        qparse.parse_quotations(
            "東証",
            "2026年12月16日(水) 1-1\nStock Quotations\n"
            "1301 100極洋 100 － 100 100 100 100 100 100 － 0"
            " 100.0 1.0 100\n")
    # 前日比が数値でない行
    with pytest.raises(ValueError):
        qparse.parse_quotations(
            "東証",
            "2026年12月16日(水) 1-1\nStock Quotations\n"
            "1301 100極洋 100 100 100 100 100 100 100 100 － abc"
            " 100.0 1.0 100\n")
    # 売買高が数値でない行
    with pytest.raises(ValueError):
        qparse.parse_quotations(
            "東証",
            "2026年12月16日(水) 1-1\nStock Quotations\n"
            "1301 100極洋 100 100 100 100 100 100 100 100 － 0"
            " 100.0 abc 100\n")
    # 表形式行に価格セルがある（想定外形式）
    with pytest.raises(ValueError):
        qparse.parse_quotations(
            "東証",
            "2026年12月16日(水) 1-1\nStock Quotations\n"
            "| 1301 | 100極洋 | 100 | 100 |\n")
    # 重複コード
    row = TSE_TEXT.splitlines()[4]
    with pytest.raises(ValueError):
        qparse.parse_quotations(
            "東証", TSE_TEXT.replace("2026年12月16日(水曜日) 2-1",
                                     row + "\n2026年12月16日(水曜日) 2-1"))
    # 名証: 想定外の行形式
    with pytest.raises(ValueError):
        qparse.parse_quotations(
            "名証",
            "名古屋証券取引所日報 2026年12月17日 （木曜日）\n"
            "17660 ●東建コーポ 100 200 300\n")
    # 名証: 重複コード
    with pytest.raises(ValueError):
        qparse.parse_quotations(
            "名証", NSE_TEXT.replace("66230", "17660"))


def test_fetch_pdf_http_error_and_non_pdf(monkeypatch):
    class FakeResponse:
        def __init__(self, status, content=b""):
            self.status_code = status
            self.content = content

    class FakeClient:
        def __init__(self, response):
            self._response = response

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def get(self, url):
            return self._response

    monkeypatch.setattr(
        qsvc.httpx, "Client",
        lambda **kw: FakeClient(FakeResponse(404)))
    with pytest.raises(RuntimeError, match="HTTP 404"):
        qsvc._fetch_pdf("https://example.invalid/x.pdf")
    monkeypatch.setattr(
        qsvc.httpx, "Client",
        lambda **kw: FakeClient(FakeResponse(200, b"<html>")))
    with pytest.raises(RuntimeError, match="PDFではない"):
        qsvc._fetch_pdf("https://example.invalid/x.pdf")
    monkeypatch.setattr(
        qsvc.httpx, "Client",
        lambda **kw: FakeClient(FakeResponse(200, b"%PDF-1.5 x")))
    assert qsvc._fetch_pdf("https://example.invalid/x.pdf") == b"%PDF-1.5 x"


def test_scan_inbox_missing_dir_and_invalid_date(db, tmp_path):
    assert qsvc.scan_inbox(lambda: _db_ctx(db), tmp_path / "none") == []
    inbox = tmp_path / "inbox"
    inbox.mkdir()
    (inbox / "stq_20261340.pdf").write_bytes(
        b"%PDF-1.5 Pentaho Reporting Engine")
    (inbox / "stq_20261216.pdf").write_bytes(
        b"%PDF-1.5 Pentaho Reporting Engine")
    results = qsvc.scan_inbox(
        lambda: _db_ctx(db), inbox, convert=_fake_convert(TSE_TEXT),
        stable_seconds=0)
    assert [r["status"] for r in results] == ["success", "failed"]
    assert (inbox / "failed" / "stq_20261340.pdf").exists()


def test_scan_inbox_skips_vanished_file(db, tmp_path):
    inbox = tmp_path / "inbox"
    inbox.mkdir()
    (inbox / "stq_20261215.pdf").symlink_to(tmp_path / "gone.pdf")
    (inbox / "stq_20261216.pdf").write_bytes(
        b"%PDF-1.5 Pentaho Reporting Engine")
    results = qsvc.scan_inbox(
        lambda: _db_ctx(db), inbox, convert=_fake_convert(TSE_TEXT),
        stable_seconds=0)
    assert [r["status"] for r in results] == ["success"]


def test_crawl_attempts_exhausted(db):
    for _ in range(3):
        qstore.record_import(
            db, "福証", date(2026, 12, 17), status="failed",
            row_count=0, no_trade_count=0, error="x",
            source="u", file_hash=None)
    # 試行記録の created_at は実時刻で入るため、最後の試行日
    # 12/18(金)へ固定し、実日付に依存しないようにする
    db.execute(
        "UPDATE quotation_imports SET created_at = %s",
        (datetime(2026, 12, 18, 9, 5, tzinfo=JST),))
    db.commit()
    # 次の営業日12/21(月曜)の朝: 前取引日12/18分は取得するが、
    # 3回失敗した福証12/17分は再試行しない（土日は取得自体を
    # しないため、営業日で確認する。Issue #610）
    now = datetime(2026, 12, 21, 9, 5, tzinfo=JST)
    fetched = []
    qsvc.crawl_due(
        lambda: _db_ctx(db), now,
        fetch_pdf=lambda url: fetched.append(url) or b"%PDF-",
        convert=_fake_convert(FSE_TEXT))
    assert len(fetched) == 3
    assert all("20261218" in u for u in fetched)
    assert not any("20261217" in u and "fse" in u for u in fetched)


def test_watcher_one_iteration(monkeypatch, tmp_path):
    import asyncio

    calls = []
    monkeypatch.setattr(
        qsvc, "scan_inbox", lambda db, inbox: calls.append(("scan", inbox)))
    monkeypatch.setattr(
        qsvc, "crawl_due", lambda db, now: calls.append(("crawl", now)))

    async def run_once():
        task = asyncio.create_task(qsvc.quotation_watcher(
            db=lambda: None, inbox_dir=str(tmp_path), poll_seconds=0.01,
            now_fn=lambda: datetime(2026, 12, 18, 9, 5, tzinfo=JST)))
        await asyncio.sleep(0.05)
        task.cancel()
        try:
            await task
        except asyncio.CancelledError:
            pass

    asyncio.run(run_once())
    assert calls[0][0] == "scan"
    assert any(c[0] == "crawl" for c in calls)


# ---------------------------------------------------------------- summary

def test_summary_shows_all_markets_and_failure(client, db):
    seed_settings(db)
    seed_stock_holding(db)
    qstore.record_import(
        db, "東証", date(2026, 12, 16), status="success",
        row_count=4459, no_trade_count=249, error=None,
        source="stq_20261216.pdf", file_hash="abc")
    qstore.record_import(
        db, "福証", date(2026, 12, 17), status="failed",
        row_count=0, no_trade_count=0,
        error="日報PDFを取得できませんでした（HTTP 404）",
        source="https://example.invalid/x.pdf", file_hash=None)
    db.commit()
    html = client.get("/summary").text
    assert "株式相場表の取り込み" in html
    for market in ("東証", "名証", "福証", "札証"):
        assert market in html
    assert "4,459" in html or "4459" in html
    assert "日報PDFを取得できませんでした" in html
    assert "まだ取り込んでいません" in html  # 名証・札証
