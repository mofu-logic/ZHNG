"""現在値の読み口 current_prices への結合（Issue #776）。

定義（銘柄ごとに終値のある直近行の終値）は current_prices VIEW
（マイグレーション 0028）に集約する。ここはその読み口への結合の
形だけを持つ。

一覧系の結合は LATERAL で銘柄ごとに評価させる。VIEW を直接
結合すると、通常は VIEW 全件（daily_snapshots 約105万行から
銘柄ごとの直近終値を取る評価）を済ませてから結合する形になり、
フィルタ＋ソートの組み合わせではプランナが計画を変えて表示行
ごとに VIEW を再評価する（DB内部の実質N+1。AIスクリーニング
優待「あり」＋ソート154行で約8.0秒、1行あたり約50ms）。
OFFSET 0 はその平坦化を止める最適化フェンスで、銘柄ごとに
部分インデックス（0029）で直近終値を引く形に固定される
（同じ実測で約13ms）。指標の読み口 current_indicators の結合
（core.current_indicators、#717）と同型。結果は変わらない。
"""


def prices_join_sql(code_expr, alias="cp"):
    """読み口を銘柄ごとに引く LEFT JOIN LATERAL の SQL。

    結合先 {alias} には current_prices の全列（code・price・
    captured_at）が使える。終値が一度も無い銘柄は行が残り
    {alias} の列は NULL になる。code_expr は結合元の銘柄
    コード式。
    """
    return (
        " LEFT JOIN LATERAL ("
        "  SELECT * FROM current_prices"
        f"  WHERE code = {code_expr} OFFSET 0"
        f" ) {alias} ON true"
    )
