"""指標・配当の読み口 current_indicators への結合（Issue #577）。

定義（項目ごとに値のある直近行、配当は最新開示）は
current_indicators VIEW（マイグレーション 0033・0034・0052）に集約する。
ここはその読み口への結合の形だけを持つ。

一覧系の結合は LATERAL で銘柄ごとに評価させる。VIEW を直接
結合するとプランナが全銘柄分を評価してから結合する形になり、
合成データ（4,000銘柄・24万行）で候補一覧の結合が約1.1秒
かかった。OFFSET 0 はその平坦化を止める最適化フェンスで、
同じ実測で約63msになる。結果は変わらない。
"""
from datetime import date

# 会社予想が無い銘柄でPERを空欄に確定させる印。読み口はPERか
# その開示日のある直近行を選ぶため、予想が無い場合はこの日付を
# per_disc_date に入れて古いPERを出さない（Issue #948）。
# 開示日として表示しない（PERが空欄のときは日付も出さない）。
NO_FORECAST_PER_DISC_DATE = date(1900, 1, 1)


def indicators_join_sql(code_expr, alias="snap"):
    """読み口を銘柄ごとに引く LEFT JOIN LATERAL の SQL。

    結合先 {alias} には current_indicators の全列（snap_date・
    prev_close・配当・PER・PBR・自己資本比率・時価総額・ROEと
    各開示日）が使える。code_expr は結合元の銘柄コード式。
    PERの開示日 per_disc_date はVIEWの列にせず（#948）、
    fetch_indicators が daily_snapshots から直接引く。
    """
    return (
        " LEFT JOIN LATERAL ("
        "  SELECT * FROM current_indicators"
        f"  WHERE code = {code_expr} OFFSET 0"
        f" ) {alias} ON true"
    )


def fetch_indicators(conn, code):
    """1銘柄の指標・配当の読み口の行を返す。無ければ None。

    PERの根拠開示日 per_disc_date は、PERまたはその開示日の
    ある直近行から直接引いて添える（Issue #948）。
    """
    return conn.execute(
        "SELECT ci.*, ("
        "  SELECT per_disc_date FROM daily_snapshots"
        "  WHERE code = ci.code"
        "    AND (per IS NOT NULL OR per_disc_date IS NOT NULL)"
        "  ORDER BY snap_date DESC LIMIT 1"
        ") AS per_disc_date"
        " FROM current_indicators ci WHERE ci.code = %s",
        (code,)).fetchone()
