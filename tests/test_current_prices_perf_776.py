"""Issue #776: 現在値の読み口 current_prices への結合を銘柄ごとに引く。

current_prices（銘柄ごとに終値のある直近行を取る DISTINCT ON の
VIEW）を素の JOIN で結合すると、通常は VIEW 全件（約105万行）を
評価してから結合し、フィルタ＋ソートの組み合わせではプランナが
計画を変えて表示行ごとに VIEW を再評価する（DB内部の実質N+1。
AIスクリーニング優待「あり」＋ソート154行で約8.0秒）。
指標の読み口 current_indicators（#717）と同じく、LATERAL＋
最適化フェンス（OFFSET 0）で銘柄ごとにインデックス参照させる。

ここでは結合の形（素の JOIN が一覧系クエリに残っていないこと）と、
結合の意味（直近終値・終値が無い銘柄は行を残して NULL）が
変わらないことを固定する。速度そのものは本番実測で確かめる。
"""
import re

from app.core import ai_screening_table, candidates, stock_list
from app.core.current_prices import prices_join_sql
from app.routes.pages import summary

_PLAIN_JOIN = re.compile(r"(?<!LATERAL \(SELECT \* FROM )JOIN current_prices")


def test_prices_join_sql_is_lateral_with_fence():
    sql = prices_join_sql("u.code", "cp")
    assert "LEFT JOIN LATERAL" in sql
    assert "FROM current_prices" in sql
    assert "WHERE code = u.code" in sql
    assert "OFFSET 0" in sql
    assert ") cp ON true" in sql


def test_list_queries_do_not_plain_join_current_prices():
    """一覧系クエリに current_prices の素の結合が残っていないこと。"""
    queries = {
        "ai_screening": ai_screening_table._SELECT_SQL,
        "stock_list": stock_list._SELECT_SQL,
        "stock_list_candidate_only":
            stock_list._CANDIDATE_ONLY_SQL,
    }
    for name, sql in queries.items():
        assert not _PLAIN_JOIN.search(sql), name
        assert "LEFT JOIN LATERAL" in sql, name


def test_candidates_queries_do_not_plain_join_current_prices(db):
    """購入候補一覧・到達候補の実行SQLにも素の結合が無いこと。

    実行SQLは関数内の組み立てなので、発行されるクエリを捕捉する。
    """
    captured = []

    class _Conn:
        def execute(self, sql, params=()):
            captured.append(sql)
            return _Cursor()

    class _Cursor:
        def fetchall(self):
            return []

    candidates.list_candidate_rows(_Conn())
    candidates.candidates_at_target(_Conn())
    assert len(captured) == 2
    for sql in captured:
        assert not _PLAIN_JOIN.search(sql), sql
        assert "LEFT JOIN LATERAL" in sql, sql


def _seed_snapshot(db, code, snap_date, close):
    db.execute(
        "INSERT INTO daily_snapshots(code, snap_date, close_price)"
        " VALUES (%s, %s, %s)",
        (code, snap_date, close))


def test_prices_join_picks_latest_close_and_keeps_priceless(db):
    """最新行の終値が NULL なら直近終値、終値が一度も無ければ NULL。"""
    _seed_snapshot(db, "1301", "2026-12-16", 1100)
    _seed_snapshot(db, "1301", "2026-12-17", None)
    _seed_snapshot(db, "1302", "2026-12-17", None)
    db.commit()
    rows = db.execute(
        "SELECT u.code, cp.price FROM (VALUES ('1301'), ('1302'),"
        " ('1303')) AS u(code)"
        + prices_join_sql("u.code", "cp")
        + " ORDER BY u.code").fetchall()
    assert [(r["code"], r["price"]) for r in rows] == [
        ("1301", 1100), ("1302", None), ("1303", None)]


def test_summary_priceless_count_unchanged(db):
    """株価未取得の保有銘柄数の意味が変わらないこと。"""
    for code in ("1301", "1302"):
        db.execute(
            "INSERT INTO stocks(code, name) VALUES (%s, %s)",
            (code, code))
        db.execute(
            "INSERT INTO holdings(code, account_type, avg_price,"
            " shares) VALUES (%s, '特定', 1000, 100)", (code,))
    _seed_snapshot(db, "1301", "2026-12-17", 1100)
    db.commit()
    assert summary._priceless_count(db) == 1
