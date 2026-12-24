"""画面共通のヘルパー（pages サブパッケージ）。

複数の画面や画面外（main.py／routes/holdings.py）から使う
ヘルパーだけをここに置く。画面が1つだけ使うヘルパーは
その画面のモジュールに置く。
"""
import re
from datetime import timedelta


def _prev_trading_date(d, prev_snap_date):
    if prev_snap_date:
        return prev_snap_date
    # Fallback until two snapshot dates have accumulated: step back over
    # weekends only (exchange holidays are not accounted for).
    cur = d - timedelta(days=1)
    while cur.weekday() >= 5:
        cur -= timedelta(days=1)
    return cur


# 保存済みソート（Issue #721）: ソート状態は Cookie
# （sort_<表id>=<ソートキー>:<asc|desc>）に保存し、サーバが
# 初期描画の時点でその並びで描く。表示後に行を取り直して
# 差し替える再描画を無くすため。書き込みは base.html の
# 共通スクリプトが行い、ここでは読み取りと検証だけを持つ。
# 不正な値は保存なしとして扱う（既存ソートの不正キー扱いと同じ）。
_SORT_KEY_RE = re.compile(r"^[a-z_]+$")


def saved_sort(request, table_id):
    """Cookie の保存済みソートを (キー, 方向) で返す。無ければ (None, None)。"""
    value = request.cookies.get(f"sort_{table_id}") or ""
    key, sep, direction = value.partition(":")
    if not sep or direction not in ("asc", "desc"):
        return None, None
    if not _SORT_KEY_RE.match(key):
        return None, None
    return key, direction
