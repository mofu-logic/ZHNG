"""画面共通のヘルパー（pages サブパッケージ）。

複数の画面や画面外（main.py／routes/holdings.py）から使う
ヘルパーだけをここに置く。画面が1つだけ使うヘルパーは
その画面のモジュールに置く。
"""
import re
from datetime import timedelta
from urllib.parse import unquote

from starlette.datastructures import QueryParams

from app.core.judgments import normalize_policy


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


# 保存済みフィルタ（Issue #760、#910 で全フィルタへ拡大）:
# フィルタ入力一式を Cookie（filter_<表id>、値は条件の
# クエリ文字列を encodeURIComponent したもの）に保存し、サーバが
# 初期描画の時点で絞り込んで描く（ソート保存 #721 と同じ方式。
# DESIGN.md 第6節）。書き込みは base.html の共通スクリプト
# （saveFilterCookie）が行い、ここでは読み取りと検証だけを持つ。
# 許可キー以外・長すぎる値は捨て、安全に初期状態へ落とす。
_FILTER_COOKIE_MAX = 3000
_FILTER_VALUE_MAX = 200


def saved_filter(request, table_id, allowed_keys):
    """Cookie の保存済みフィルタを QueryParams で返す。無ければ空。"""
    value = request.cookies.get(f"filter_{table_id}") or ""
    if not value or len(value) > _FILTER_COOKIE_MAX:
        return QueryParams()
    try:
        decoded = unquote(value, errors="strict")
    except (UnicodeDecodeError, ValueError):
        return QueryParams()
    items = [(k, v) for k, v in QueryParams(decoded).multi_items()
             if k in allowed_keys and len(v) <= _FILTER_VALUE_MAX]
    return QueryParams(items)


def initial_filter(request, table_id, allowed_keys):
    """初期表示のフィルタ条件。URL明示指定を保存値より優先する。"""
    qp = request.query_params
    if any(k in allowed_keys for k in qp.keys()):
        return QueryParams([(k, v) for k, v in qp.multi_items()
                            if k in allowed_keys])
    return saved_filter(request, table_id, allowed_keys)


def filter_state(qp, allowed_keys):
    """テンプレートの入力欄復元用に、条件を dict 化する。

    複数値の policy はリスト、他は先頭の値（無ければ空文字）。
    """
    state = {k: qp.get(k) or "" for k in allowed_keys}
    if "policy" in allowed_keys:
        # 旧表記で保存されたフィルタも新表記で復元する（#1017）。
        state["policy"] = [normalize_policy(v)
                           for v in qp.getlist("policy")]
    return state
