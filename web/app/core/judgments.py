"""銘柄の判断（stock_judgments）のサービス層。

#114 で配当・優待マスタ（dividend_benefits）から判断列を分離した
際に benefits 節へ置いた判断の読み書きを、関心事を分けるため
独立モジュールへ切り出した（純粋な移動、振る舞いは変えない）。

db.py と config.py にのみ依存する services.py の方針を引き継ぎ、
このモジュールは他のサービス層モジュールに依存しない（循環
import を作らない）。関数は接続済みの conn を受け取り、
呼び出し側がコミットする。
"""

# ------------------------------------------------------------- judgments

JUDGMENT_FIELDS = (
    "judgment_on", "judgment_note", "policy", "funding_target",
)


def get_stock_judgment(conn, code):
    """One stock judgment row (or None when there is no row yet)."""
    return conn.execute(
        "SELECT code, judgment_on, judgment_note, policy, funding_target"
        " FROM stock_judgments WHERE code = %s",
        (code,),
    ).fetchone()


def upsert_stock_judgment(conn, code, **fields):
    """Create or partially update the judgment for a stock (#114).

    Only the fields present in `fields` are written: omitted fields
    keep their stored value, a field explicitly set to None is
    cleared. Returns False when the code is not in the stock master
    (the caller turns that into a 404).
    """
    stock = conn.execute(
        "SELECT 1 FROM stocks WHERE code = %s", (code,)
    ).fetchone()
    if stock is None:
        return False
    fields = {k: v for k, v in fields.items() if k in JUDGMENT_FIELDS}
    if not fields:
        conn.execute(
            "INSERT INTO stock_judgments(code) VALUES (%s)"
            " ON CONFLICT(code) DO NOTHING",
            (code,),
        )
        return True
    cols = list(fields)
    conn.execute(
        f"INSERT INTO stock_judgments(code, {', '.join(cols)})"
        f" VALUES ({', '.join(['%s'] * (len(cols) + 1))})"
        " ON CONFLICT(code) DO UPDATE SET "
        + ", ".join(f"{c} = EXCLUDED.{c}" for c in cols),
        (code, *fields.values()),
    )
    return True
