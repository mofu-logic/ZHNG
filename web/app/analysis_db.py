"""解析用DB（stock_analysis）への読み取り接続の共通入口。

webは解析用DBを読むだけとし、APIキーは持たない（ADR 016）。
接続URL・パスワードを例外・ログへ含めない。
"""
import os
from contextlib import contextmanager
from functools import partial

import psycopg
from psycopg.rows import dict_row


def analysis_db_factory():
    """解析用DB接続ファクトリ。未設定なら理由付き RuntimeError。"""
    url = os.environ.get("ANALYSIS_DATABASE_URL")
    if not url:
        raise RuntimeError(
            "解析用DBへの接続が未設定のため、J-Quants蓄積データを"
            "参照できません")
    return partial(psycopg.connect, url, row_factory=dict_row,
                   connect_timeout=5)


@contextmanager
def analysis_db_conn(factory=None):
    """解析用DB接続を開く。失敗は理由付き RuntimeError に整える。"""
    factory = factory or analysis_db_factory()
    try:
        conn = factory()
    except Exception as e:
        raise RuntimeError(
            "解析用DBへ接続できませんでした"
            f"（{type(e).__name__}）")
    # factory が context manager を返す形（テストの差し替え）にも対応する
    entered = None
    if not hasattr(conn, "execute") and hasattr(conn, "__enter__"):
        entered = conn
        conn = conn.__enter__()
    try:
        yield conn
    finally:
        try:
            if entered is not None:
                entered.__exit__(None, None, None)
            else:
                conn.close()
        except Exception:
            pass
