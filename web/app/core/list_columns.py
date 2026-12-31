"""保有銘柄一覧・購入候補の列定義と表示モード（Issue #956）。

両画面は「通常／優待」の表示モードを持ち、列の表示は画面×
モードごとに Cookie（columns_<表id>_<モード>、隠す列キーの
カンマ区切り）へ保存する。モード自体も画面ごとに Cookie
（mode_<表id>）で覚える。保存が無ければモード定義どおりの
列を出す。後から増えた列は保存済みの「隠す列」に入っていない
ため表示側に倒れ、消えた列の保存値は無視する。識別列
（銘柄コード・銘柄名）は固定で隠せない。

サーバが初期描画の時点で Cookie を読み、隠す列を nth-child の
スタイルとして出す（表示後に列が消えるちらつきを避ける）。
切り替えの操作と保存の書き込みは base.html の共通スクリプトが
行い、ここでは読み取りと検証だけを持つ（ソート・フィルタ保存
と同じ方式）。列定義の正はこのモジュールで、テンプレートの
見出しはここから描く。行のセル順もこの定義の順に合わせる。
"""

from urllib.parse import unquote

MODES = ("normal", "benefit")


def _col(key, label, modes, sort=None, num=False, fixed=False,
         css="", sort_type=None):
    return dict(key=key, label=label, modes=modes, sort=sort,
                num=num, fixed=fixed, css=css,
                sort_type=sort_type or ("num" if num else "str"))


# 保有銘柄一覧の列。通常は現行の列＋優待（状態）、優待は旧マスタ
# の一覧に現在値・権利確定月を足した組。優待更新日は行の右側で
# 操作のすぐ左、通常モードの初期表示には入れない。
HOLDING_COLUMNS = [
    _col("code", "銘柄コード", MODES, sort="code", fixed=True),
    _col("name", "銘柄名", MODES, sort="name", fixed=True,
         css="name-col"),
    _col("account", "口座", ("normal",), sort="account"),
    _col("broker", "証券会社", ("normal",), sort="broker"),
    _col("cur_price", "現在値", MODES, sort="cur_price", num=True),
    _col("avg_price", "平均取得単価", ("normal",), sort="avg_price",
         num=True),
    _col("shares", "株数", ("normal",), sort="shares", num=True),
    _col("value", "評価額", ("normal",), sort="value", num=True),
    _col("pnl", "損益額", ("normal",), sort="pnl", num=True),
    _col("pnl_ratio", "損益率", ("normal",), sort="pnl_ratio",
         num=True),
    _col("y_buy", "取得利回り", ("normal",), sort="y_buy", num=True),
    _col("y_now", "配当利回り", MODES, sort="y_now", num=True),
    _col("div_amt", "年間配当予想", ("normal",), sort="div_amt",
         num=True),
    _col("benefit_status", "優待", MODES, sort="benefit_status"),
    _col("benefit_months", "権利確定月", ("benefit",),
         sort="benefit_months"),
    _col("benefit_desc", "優待内容", ("benefit",),
         sort="benefit_desc"),
    _col("benefit_value", "優待体感額", MODES, sort="benefit",
         num=True),
    _col("yb_now", "優待込み利回り", MODES, sort="yb_now", num=True),
    _col("policy", "方針", ("normal",), sort="policy"),
    _col("judgment_on", "判断日", ("normal",), sort="judgment_on"),
    _col("judgment_note", "判断メモ", ("normal",)),
    _col("funding", "売却候補", ("normal",), sort="funding"),
    _col("benefit_updated_on", "優待更新日", ("benefit",),
         sort="benefit_updated_on"),
    _col("ops", "操作", ("benefit",)),
]

# 購入候補の列。通常は現行から1株配当・配当予想の開示日を外した
# 組（CSVエクスポートには残す）。優待は保有の優待モードと同じ列
# ＋方針・優先度（候補の判断に使うため、優待更新日の左）。
CANDIDATE_COLUMNS = [
    _col("code", "銘柄コード", MODES, sort="code", fixed=True),
    _col("name", "銘柄名", MODES, sort="name", fixed=True,
         css="name-col"),
    _col("benefit_status", "優待", MODES, sort="benefit"),
    _col("close_price", "現在値", MODES, sort="close_price",
         num=True),
    _col("change", "前日比", ("normal",), sort="change", num=True),
    _col("dividend_yield", "配当利回り", MODES,
         sort="dividend_yield", num=True),
    _col("per", "PER（会社予想）", ("normal",), sort="per", num=True),
    _col("pbr", "PBR", ("normal",), sort="pbr", num=True),
    _col("equity_ratio", "自己資本比率", ("normal",),
         sort="equity_ratio", num=True),
    _col("roe", "ROE", ("normal",), sort="roe", num=True),
    _col("benefit_months", "権利確定月", ("benefit",),
         sort="benefit_months"),
    _col("benefit_desc", "優待内容", ("benefit",),
         sort="benefit_desc"),
    _col("benefit_value", "優待体感額", ("benefit",),
         sort="benefit_value", num=True),
    _col("benefit_yield", "優待込み利回り", ("benefit",),
         sort="benefit_yield", num=True),
    _col("policy", "方針", MODES, sort="policy"),
    _col("priority", "優先度", MODES, sort="priority"),
    _col("memo", "メモ", ("normal",), sort="memo"),
    _col("target_price", "希望購入価格", ("normal",),
         sort="target_price", num=True),
    _col("judgment", "判断更新日", ("normal",), sort="judgment"),
    _col("benefit_updated_on", "優待更新日", ("benefit",),
         sort="benefit_updated_on"),
    _col("ops", "操作", MODES),
]


def display_mode(request, table_id):
    """Cookie の保存済み表示モード。無効・無ければ通常。"""
    mode = request.cookies.get(f"mode_{table_id}") or ""
    return mode if mode in MODES else "normal"


def hidden_column_keys(request, table_id, columns, mode):
    """初期描画で隠す列キーの集合。

    保存（columns_<表id>_<モード>）があればその「隠す列」を使い、
    無ければモード定義に無い列を隠す。固定列は保存値でも隠さ
    ない。未知のキーは無視する。
    """
    raw = request.cookies.get(f"columns_{table_id}_{mode}")
    if raw is not None:
        raw = unquote(raw)
    known = {c["key"] for c in columns}
    fixed = {c["key"] for c in columns if c["fixed"]}
    if raw is None:
        hidden = {c["key"] for c in columns if mode not in c["modes"]}
    else:
        hidden = {k for k in raw.split(",") if k in known}
    return hidden - fixed


def column_style(table_id, columns, hidden):
    """隠す列を nth-child で消すスタイル本文（初期描画用）。"""
    rules = []
    for idx, col in enumerate(columns, start=1):
        if col["key"] in hidden:
            rules.append(
                f"#{table_id} th:nth-child({idx}),"
                f"#{table_id} td:nth-child({idx}){{display:none}}")
    return "".join(rules)


def list_view_context(request, table_id, columns):
    """テンプレートへ渡す表示モード・列・初期スタイル一式。"""
    mode = display_mode(request, table_id)
    hidden = hidden_column_keys(request, table_id, columns, mode)
    return dict(
        display_mode=mode,
        list_columns=columns,
        column_style=column_style(table_id, columns, hidden),
    )
