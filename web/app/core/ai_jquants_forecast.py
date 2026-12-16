"""J-Quants最新予想を返すAI相談文脈側の入口（Issue #487）。

web側は解析用DBへ銘柄コードで問い合わせるだけとし、APIキーは
持たない。未設定・接続不可・未蓄積でも例外を投げず、不足として
明示する文字列を返して相談を落とさない。理由に接続URLや
パスワードを含めない。
"""

import os
from functools import partial

import psycopg
from psycopg.rows import dict_row

from app.jquants_fins import (
    forecast_inputs, format_forecast_text, latest_forecast)

_MISSING_NOTE = "この情報は不足として明示し、推測で補わないでください。"


def _unavailable(reason):
    return {"status": "unavailable", "reason": reason,
            "forecast": None,
            "text": f"業績予想（J-Quants）を取得できませんでした。"
                    f"理由: {reason}。{_MISSING_NOTE}"}


def fetch_latest_forecast(code, db=None):
    """銘柄の最新予想を {status, text, reason, forecast} で返す。

    forecast は計算済み指標（#489）の入力になる構造化予想で、
    取れない場合は None。例外は投げない。
    """
    factory = db
    if factory is None:
        url = os.environ.get("ANALYSIS_DATABASE_URL")
        if not url:
            return _unavailable("解析用DBへの接続が未設定です")
        factory = partial(psycopg.connect, url, row_factory=dict_row,
                          connect_timeout=5)
    conn = None
    try:
        conn = factory()
        row = latest_forecast(conn, code)
    except Exception as e:
        return _unavailable(
            f"解析用DBへ接続できないか、参照に失敗しました"
            f"（{type(e).__name__}）")
    finally:
        if conn is not None:
            try:
                conn.close()
            except Exception:
                pass
    if row is None:
        reason = "この銘柄の業績予想は未蓄積です"
        return {"status": "no_data", "reason": reason,
                "forecast": None,
                "text": f"{reason}（J-Quants無料枠は12週間遅延で、"
                        f"初回蓄積の途中でもあり得ます）。"
                        f"{_MISSING_NOTE}"}
    return {"status": "ok", "reason": None,
            "forecast": forecast_inputs(row),
            "text": format_forecast_text(row)}
