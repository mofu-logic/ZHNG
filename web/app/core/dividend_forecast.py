"""最新開示の配当予想（配当予想の表示元の入口、Issue #577）。

配当予想の表示・計算は、画面ごとに保存場所を見に行かず、この
入口だけを見る。入口の定義は「日次スナップショット履歴の中で
開示日が最も新しい配当予想」で、値・開示日・出所を返す。
開示日が未記録の行は、その行の日付時点で表示されていた値と
して扱い、行の日付を実効日として開示日と比べる（移行前の
マスタ値など、開示日が分からないまま表示されていた値を、
古い開示の値で無言に置き換えないため）。

- 流れは「蓄積データ（J-Quants財務サマリー）→ 日次
  スナップショット → 配当・優待画面」。マスタ
  （dividend_benefits）は配当を持たず、優待の手入力とマスタ画面に
  出す銘柄の登録だけを担う。
- 最新行ではなく開示日（実効日）で選ぶため、相場表取り込み直後で
  最新行の配当列が空でも、また古い開示の値が新しい行に入って
  いても、最新開示の値が安定して出る。
- 将来、IR資料から拾った配当予想（開示日・出典付きの別記録）を
  足すときは、この入口の中でスナップショット側と開示日を比べて
  新しい方を返す上書き層にする。日次スナップショットの履歴
  自体は書き換えない（Issue #538）。
"""
from app.formatting import fnum

# 実効日の新しい順。同日なら開示日付きを優先し、次に行の日付。
_ORDER_SQL = (
    " ORDER BY COALESCE(dividend_disc_date, snap_date) DESC,"
    "  dividend_disc_date DESC NULLS LAST, snap_date DESC LIMIT 1"
)


def dividend_join_sql(code_expr, alias="div"):
    """最新開示の配当予想を引く LEFT JOIN LATERAL の SQL。

    結合先は {alias}.dividend_forecast / {alias}.dividend_disc_date /
    {alias}.dividend_yield（配当行に保存された利回り）。
    code_expr は結合元の銘柄コード式（例: "h.code"）。一覧系の
    画面・APIはこの結合を通してだけ配当予想を見る。
    """
    return (
        " LEFT JOIN LATERAL ("
        "  SELECT dividend_forecast, dividend_disc_date,"
        "         dividend_yield"
        "  FROM daily_snapshots"
        f"  WHERE code = {code_expr}"
        "   AND dividend_forecast IS NOT NULL"
        + _ORDER_SQL +
        f" ) {alias} ON true"
    )


def dividend_value_sql(alias="div"):
    """1株配当の数値式（無い銘柄は 0）。ソート・利回り計算用。"""
    return f"COALESCE({alias}.dividend_forecast, 0)"


def latest_dividend(conn, code):
    """1銘柄の最新開示の配当予想を返す。無ければ None。

    戻り値は {"value": 円, "disc_date": 開示日 or None,
    "effective_date": 実効日（開示日、未記録なら行の日付）,
    "source": 出所の文言}。AI相談文脈と銘柄詳細が使う。
    """
    row = conn.execute(
        "SELECT dividend_forecast, dividend_disc_date, snap_date"
        " FROM daily_snapshots"
        " WHERE code = %s AND dividend_forecast IS NOT NULL"
        + _ORDER_SQL,
        (code,),
    ).fetchone()
    if row is None:
        return None
    disc = row["dividend_disc_date"]
    if disc is not None:
        source = ("日次スナップショット（J-Quantsの年間配当予想・"
                  f"会社予想、開示日: {disc.isoformat()}、"
                  "無料枠は12週間遅延）")
    else:
        source = ("日次スナップショット（会社予想、開示日は未記録。"
                  "J-Quants反映後に開示日が入ります）")
    return {"value": fnum(row["dividend_forecast"]),
            "disc_date": disc,
            "effective_date": disc or row["snap_date"],
            "source": source}
