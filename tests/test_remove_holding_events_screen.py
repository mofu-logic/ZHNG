"""保有イベント画面（/holding-events）の廃止後の期待する振る舞い。

廃止に先立って定義するテストであり、実装はまだ存在しない
（画面は現行どおり動いている）状態で書かれている。そのため
仕様1〜3のテストは、現行では 200 が返る／サイドバーにリンクが
存在するという「期待した理由」で失敗する（Red）ことが
期待動作である。仕様4の回帰ガードだけは現行でも合格する。

仕様:
1. GET /holding-events は 404 を返す。
2. GET /holding-events/rows（クエリ付き含む）は 404 を返す。
3. 画面共通のサイドバー（base.html）に /holding-events への
   リンクが含まれない（適当な1画面の応答HTMLで確認する）。
4. 回帰ガード: 銘柄詳細画面（/stocks/{銘柄コード}）は従来どおり
   イベント列（発生日順の表示行）を表示する。保有イベント画面の
   表示行ロジックを銘柄詳細が共有しているため、廃止後も
   壊れていないことを担保する。

実時刻・実ネットワークには依存しない（日付は固定の種データ）。
"""
import html as html_lib
import re

from conftest import seed_settings

BROKER_A = "テスト証券"
HELD_CODE = "1111"

EVENT_HEADERS = ["発生日", "証券会社", "口座区分", "種別", "発生源",
                 "内容", "適用後の保有"]


# ---------------------------------------------------------------- helpers

def _text(raw_html):
    """タグを落として空白を正規化したテキスト。"""
    stripped = re.sub(r"<[^>]+>", " ", raw_html)
    return re.sub(r"\s+", " ", html_lib.unescape(stripped)).strip()


def _section(raw_html, title):
    """見出し title を持つ h2 節の HTML（次の h2 の手前まで）。"""
    matches = list(re.finditer(r"<h2[^>]*>(.*?)</h2>", raw_html, re.S))
    for i, m in enumerate(matches):
        if title in _text(m.group(1)):
            end = (matches[i + 1].start() if i + 1 < len(matches)
                   else len(raw_html))
            return raw_html[m.start():end]
    raise AssertionError(f"節「{title}」の見出し（h2）がありません")


def _tables(section_html):
    """節内の表を (見出しセルのリスト, データ行のセルリスト) で返す。"""
    tables = []
    for table_html in re.findall(r"<table[^>]*>(.*?)</table>",
                                  section_html, re.S):
        headers = [_text(c) for c in re.findall(
            r"<th[^>]*>(.*?)</th>", table_html, re.S)]
        rows = []
        for row_html in re.findall(r"<tr[^>]*>(.*?)</tr>", table_html, re.S):
            cells = [_text(c) for c in re.findall(
                r"<td[^>]*>(.*?)</td>", row_html, re.S)]
            if cells:
                rows.append(cells)
        tables.append((headers, rows))
    return tables


def _has_date(text, iso_date):
    """ISO 形式でもスラッシュ形式でもよい日付の有無。"""
    return iso_date in text or iso_date.replace("-", "/") in text


# ---------------------------------------------------------------- seeds

def _seed_held_stock(db):
    """保有ありの基準銘柄と、そのイベント列（発生日の降順に投入）。

    イベント列の表示行ロジックは保有イベント画面と銘柄詳細で
    共有されている想定のため、詳細画面側の行で回帰を確認する。
    """
    db.execute(
        "INSERT INTO stocks(code, name, market) VALUES (%s, %s, '東証')"
        " ON CONFLICT(code) DO NOTHING",
        (HELD_CODE, "詳細テスト銘柄"),
    )
    db.execute(
        "INSERT INTO price_points(code, captured_at, price)"
        " VALUES (%s, '2026-12-01T15:00:00+09:00', %s)",
        (HELD_CODE, 1100),
    )
    db.execute(
        "INSERT INTO brokers(name) VALUES (%s)"
        " ON CONFLICT(name) DO NOTHING",
        (BROKER_A,),
    )
    db.execute(
        "INSERT INTO holdings(code, account_type, broker, avg_price,"
        " shares) VALUES (%s, '特定', %s, %s, %s)",
        (HELD_CODE, BROKER_A, 800, 100),
    )
    # 発生日の遅いイベントを先に投入する（並びは投入順ではない）。
    db.execute(
        "INSERT INTO holding_events(code, account_type, broker, kind,"
        " source_type, event_date, delta_shares, price, shares_before,"
        " shares_after, avg_price_before, avg_price_after)"
        " VALUES (%s, '特定', %s, 'add', 'manual', '2026-02-01', 50,"
        " 900, 100, 150, 800, 833.33)",
        (HELD_CODE, BROKER_A),
    )
    db.execute(
        "INSERT INTO holding_events(code, account_type, broker, kind,"
        " source_type, event_date, abs_shares, abs_avg_price,"
        " shares_after, avg_price_after)"
        " VALUES (%s, '特定', %s, 'baseline', 'manual', '2026-01-10',"
        " 100, 800, 100, 800)",
        (HELD_CODE, BROKER_A),
    )
    db.commit()


# ------------------------------------------------------------ 仕様1: 画面本体

def test_holding_events_page_returns_404(client, db):
    seed_settings(db)
    r = client.get("/holding-events")
    assert r.status_code == 404, (
        f"廃止した保有イベント画面は 404 を返す: {r.status_code}")


# ------------------------------------------------------------ 仕様2: 行フラグメント

def test_holding_events_rows_returns_404_without_query(client, db):
    seed_settings(db)
    r = client.get("/holding-events/rows")
    assert r.status_code == 404, (
        f"廃止した行フラグメントは 404 を返す: {r.status_code}")


def test_holding_events_rows_returns_404_with_query(client, db):
    seed_settings(db)
    _seed_held_stock(db)
    r = client.get(
        "/holding-events/rows",
        params={"code": HELD_CODE, "broker": BROKER_A,
                "account_type": "特定"},
    )
    assert r.status_code == 404, (
        f"クエリ付きでも行フラグメントは 404 を返す: {r.status_code}")


# ------------------------------------------------------------ 仕様3: サイドバー

def test_sidebar_has_no_holding_events_link(client, db):
    # 適当な1画面（トップ画面）の応答HTMLで、共通サイドバーに
    # 廃止した画面へのリンクが含まれないことを確認する。
    seed_settings(db)
    r = client.get("/")
    assert r.status_code == 200, r.status_code
    assert 'href="/holding-events"' not in r.text, (
        "サイドバーに /holding-events へのリンクが残っている")


# ------------------------------------------------------------ 仕様4: 回帰ガード

def test_stock_detail_still_shows_event_rows_in_date_order(client, db):
    seed_settings(db)
    _seed_held_stock(db)
    r = client.get(f"/stocks/{HELD_CODE}")
    assert r.status_code == 200, r.status_code
    section = _section(r.text, "履歴")
    assert "イベント列" in _text(section)
    tables = _tables(section)
    assert len(tables) >= 3, tables
    headers, rows = tables[2]
    assert headers == EVENT_HEADERS, headers
    # 並びは発生日の昇順（投入は降順に行っている）。
    assert len(rows) == 2, rows
    assert _has_date(" ".join(rows[0]), "2026-01-10"), rows[0]
    assert _has_date(" ".join(rows[1]), "2026-02-01"), rows[1]
    first = " ".join(rows[0])
    assert BROKER_A in first
    assert "特定" in first
    assert "保有状態" in first  # 種別（baseline の表示名）
    assert "手動" in first  # 発生源（manual の表示名）
    assert "100株" in first  # 内容／適用後の保有
