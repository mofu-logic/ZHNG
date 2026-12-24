"""最新開示の配当予想（配当予想の表示元の入口、Issue #577）。

配当予想の表示・計算は、画面ごとに保存場所を見に行かず、この
入口だけを見る。入口の定義は「日次スナップショット履歴の中で
開示日が最も新しい配当予想」で、値・開示日・出所を返す。
開示日が未記録の行は、その行の日付時点で表示されていた値と
して扱い、行の日付を実効日として開示日と比べる（移行前の
マスタ値など、開示日が分からないまま表示されていた値を、
古い開示の値で無言に置き換えないため）。ただし最新開示の値と
同値の未記録行は競合から外し、開示日付き行を選ぶ（同値の
未記録行の実効日が開示日より新しいと、開示日表示が消える
ため）。定義の実体は指標と共通の読み口 current_indicators
VIEW（項目ごとに値のある直近行を返す、マイグレーション
0033・0034・0052）に集約し、ここはその配当列への入口だけを持つ。

- 流れは「蓄積データ（J-Quants財務サマリー）→ 日次
  スナップショット → 配当・優待画面」。優待の手入力は
  benefits が持ち、マスタ画面はその優待「あり」で絞って引く
  （Issue #614）。
- 最新行ではなく開示日（実効日）で選ぶため、相場表取り込み直後で
  最新行の配当列が空でも、また古い開示の値が新しい行に入って
  いても、最新開示の値が安定して出る。
- 将来、IR資料から拾った配当予想（開示日・出典付きの別記録）を
  足すときは、この入口の中でスナップショット側と開示日を比べて
  新しい方を返す上書き層にする。日次スナップショットの履歴
  自体は書き換えない（Issue #538）。
"""
from app.core.current_indicators import indicators_join_sql
from app.formatting import fnum


def dividend_join_sql(code_expr, alias="div"):
    """最新開示の配当予想を引く LEFT JOIN の SQL。

    結合先は読み口 current_indicators で、{alias}.dividend_forecast
    / {alias}.dividend_disc_date が使える。配当利回りは保存値
    （dividend_yield）には依存せず、core.yield_change の共通式で
    1株配当÷現在値を都度計算する（Issue #586）。code_expr は
    結合元の銘柄コード式（例: "h.code"）。一覧系の画面・APIは
    この結合を通してだけ配当予想を見る。
    """
    return indicators_join_sql(code_expr, alias)


def dividend_value_sql(alias="div"):
    """1株配当の数値式（無い銘柄は 0）。ソート・金額計算用。

    利回り計算には使わない（配当予想が無い銘柄の利回りは空欄と
    するため、core.yield_change の式が NULL のまま扱う）。
    """
    return f"COALESCE({alias}.dividend_forecast, 0)"


def latest_dividend(conn, code):
    """1銘柄の最新開示の配当予想を返す。無ければ None。

    戻り値は {"value": 円, "disc_date": 開示日 or None,
    "effective_date": 実効日（開示日、未記録なら行の日付）,
    "source": 出所の文言}。AI相談文脈と銘柄詳細が使う。
    """
    row = conn.execute(
        "SELECT dividend_forecast, dividend_disc_date,"
        " dividend_effective_date FROM current_indicators"
        " WHERE code = %s AND dividend_forecast IS NOT NULL",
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
            "effective_date": row["dividend_effective_date"],
            "source": source}
