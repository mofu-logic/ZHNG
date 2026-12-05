"""Issue #112: 購入候補の一覧に自己資本比率のカラムを追加する。

仕様（Issue #112 と着手前の合意）:
- 購入候補の一覧に自己資本比率のカラムを追加する。位置は PBR の次。
- データの出所は、PER・PBR と同じ Yahoo!ファイナンス日本の銘柄ページ
  （quote ページ）の「自己資本比率（実績）」。新しいページは取りに行かない。
- 実装経路は PER・PBR と同じ経路に揃える:
  パース（app.yahoo の fields 辞書、キー「自己資本比率（実績）」）
  → 保存（daily_snapshots の新しい列 equity_ratio。
    schema.sql の既存パターンどおり冪等に追加すること）
  → 一覧表示（list_candidate_rows が snap.equity_ratio を引き、
    _candidate_out / CandidateOut が equity_ratio として出す）。
- 表示先は購入候補の一覧のみ。保有株一覧や他の画面には足さない。
- 値は配当利回りと同じくパーセント単位の数値として保持し
  （例: 42.5 は 42.5%）、表示は pctv フィルタ（42.50% 形式）に揃える。
- 値が取れない銘柄（「---」表示など）の扱いは PER・PBR に揃える:
  パース結果にキーが無く、保存は NULL、一覧の値は None、
  セルは「―」表示になる。

実装担当への契約（名前の固定）:
- DB 列名・API フィールド名・行辞書のキーはすべて equity_ratio。
- 見出し文言は「自己資本比率」で、他の数値列と同じ
  sortable num 列（data-type="num"）にする。

実ネットワークには依存しない（パースはフィクスチャ文字列、
取得は test_fetch のフェイククライアント差し替え）。
"""
import asyncio
import re

import pytest
from conftest import freeze_fetch_time
from test_fetch import FakeResponse, make_fake_client
from test_parse import JP_PAGE

from app import main
from app.main import parse_jp_page

# JP_PAGE に自己資本比率（実績）を足したページ。パーセント値の
# 既存項目（配当利回り）と同じく、数値は styled number span で
# 描かれる形を模す。
EQUITY_PAGE = JP_PAGE.replace(
    "</dl>",
    '  <dt class="_DataListItem__term_a">'
    '<span class="_DataListItem__name_b">自己資本比率（実績）</span></dt>\n'
    '  <dd><span class="_StyledNumber__value_2">42.50</span></dd>\n</dl>',
)

EQUITY_DASH_PAGE = JP_PAGE.replace(
    "</dl>",
    '  <dt class="_DataListItem__term_a">'
    '<span class="_DataListItem__name_b">自己資本比率（実績）</span></dt>\n'
    "  <dd>---</dd>\n</dl>",
)


@pytest.fixture()
def no_sleep(monkeypatch):
    async def _no_sleep(*a, **k):
        return None

    monkeypatch.setattr(asyncio, "sleep", _no_sleep)
    main._fetch_lock = asyncio.Lock()


def _equity_fake_client():
    base = make_fake_client()

    class EquityClient(base):
        async def get(self, url):
            r = await super().get(url)
            if "/7777." in url and r.status_code == 200:
                return FakeResponse(200, EQUITY_PAGE)
            return r

    return EquityClient


# ------------------------------------------------------------- parse

def test_parse_equity_ratio_from_styled_number():
    _, fields = parse_jp_page(EQUITY_PAGE)
    assert fields["自己資本比率（実績）"] == 42.5


def test_parse_equity_ratio_dashes_is_absent():
    # 「---」表示の項目は、始値・高値など他の項目と同じく
    # fields に入らない（= 保存側で NULL になる）。
    _, fields = parse_jp_page(EQUITY_DASH_PAGE)
    assert "自己資本比率（実績）" not in fields


# ------------------------------------------------------------- storage

def _seed_candidate(db, code="7777"):
    db.execute(
        "INSERT INTO stocks(code, name, market)"
        " VALUES (%s, '候補', '東証')",
        (code,),
    )
    db.execute("INSERT INTO candidates(code) VALUES (%s)", (code,))
    db.commit()


def test_fetch_stores_equity_ratio_in_snapshot(
    db, monkeypatch, no_sleep
):
    freeze_fetch_time(monkeypatch)
    _seed_candidate(db)
    monkeypatch.setattr(main.httpx, "AsyncClient", _equity_fake_client())
    asyncio.run(main.fetch_all("batch"))
    row = db.execute(
        "SELECT equity_ratio, per, pbr FROM daily_snapshots"
        " WHERE code='7777'"
    ).fetchone()
    assert row is not None
    assert float(row["equity_ratio"]) == 42.5
    # PER・PBR の保存が従来どおりであることもあわせて固定する。
    assert float(row["per"]) == 11.17
    assert float(row["pbr"]) == 1.23


def test_fetch_stores_null_when_equity_ratio_missing(
    db, monkeypatch, no_sleep
):
    # 自己資本比率がページに無い銘柄は、PER・PBR が取れない場合と
    # 同じく NULL で保存される（0 や空文字にはならない）。
    freeze_fetch_time(monkeypatch)
    _seed_candidate(db)
    monkeypatch.setattr(main.httpx, "AsyncClient", make_fake_client())
    asyncio.run(main.fetch_all("batch"))
    row = db.execute(
        "SELECT equity_ratio FROM daily_snapshots WHERE code='7777'"
    ).fetchone()
    assert row is not None
    assert row["equity_ratio"] is None


# ------------------------------------------------------------- list / display

def _fetch_candidate_snapshot(db, monkeypatch, client_factory):
    """候補 7777 を登録し、夜間バッチ相当の取得をフェイクで回して
    daily_snapshots を作る（保存段のテストと同じ経路）。"""
    freeze_fetch_time(monkeypatch)
    _seed_candidate(db)
    monkeypatch.setattr(main.httpx, "AsyncClient", client_factory)
    asyncio.run(main.fetch_all("batch"))


def test_candidate_list_api_includes_equity_ratio(
    client, db, monkeypatch, no_sleep
):
    _fetch_candidate_snapshot(db, monkeypatch, _equity_fake_client())
    listed = client.get("/api/v1/candidates").json()
    assert [c["code"] for c in listed] == ["7777"]
    assert listed[0]["equity_ratio"] == 42.5
    assert listed[0]["per"] == 11.17
    assert listed[0]["pbr"] == 1.23


def test_candidate_list_api_equity_ratio_none_when_missing(
    client, db, monkeypatch, no_sleep
):
    _fetch_candidate_snapshot(db, monkeypatch, make_fake_client())
    listed = client.get("/api/v1/candidates").json()
    assert listed[0]["equity_ratio"] is None


def _num_cells(page, code="7777"):
    """候補一覧の対象行から num セル（data-v, 表示文字列）を順に取る。

    列順は 現在値 / 前日比 / 1株配当 / 配当利回り / PER / PBR /
    自己資本比率 / 希望購入価格 で、自己資本比率は添字 6。
    """
    m = re.search(r"<tr>\s*<td class=\"code\">.*?%s.*?</tr>" % code,
                  page, re.S)
    assert m is not None
    return re.findall(
        r'<td class="num[^"]*" data-v="([^"]*)">([^<]*)</td>', m.group(0)
    )


def test_candidates_page_shows_equity_ratio_column_after_pbr(
    client, db, monkeypatch, no_sleep
):
    _fetch_candidate_snapshot(db, monkeypatch, _equity_fake_client())
    page = client.get("/candidates").text
    # 見出し: PBR の次、方針の前。他の数値列と同じ sortable num 列。
    assert 'class="sortable num" data-type="num" data-sort="equity_ratio">自己資本比率' in page
    assert page.index(">PBR<") < page.index(">自己資本比率<")
    assert page.index(">自己資本比率<") < page.index(">方針<")
    # セル: パーセント単位の値を pctv 形式（42.50%）で出す。
    cells = _num_cells(page)
    assert len(cells) == 8
    assert cells[6] == ("42.5", "42.50%")


def test_candidates_page_missing_equity_ratio_shows_dash(
    client, db, monkeypatch, no_sleep
):
    _fetch_candidate_snapshot(db, monkeypatch, make_fake_client())
    page = client.get("/candidates").text
    cells = _num_cells(page)
    assert len(cells) == 8
    assert cells[6] == ("0", "―")


def test_other_pages_do_not_show_equity_ratio(client, db):
    # 表示先は購入候補の一覧のみ。保有側の画面には足さない。
    assert "自己資本比率" not in client.get("/").text
    assert "自己資本比率" not in client.get("/summary").text
