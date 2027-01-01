"""銘柄一覧の列定義とモード別表示（Issue #1015）。

銘柄一覧は保有／優待／購入候補／すべての4モードを持ち、モード
ごとに表 id を分けて列の表示・フィルタ・並べ替えを別々に保存
する。列の表示は Cookie（columns_<表id>_<列組>、隠す列キーの
カンマ区切り）へ保存する。保有／購入候補の表 id と列組
（holdings／candidates の normal）は統合前の保存値をそのまま
引き継ぐため変えない。優待／すべては新しい表 id で分離する。

各モードの列の品ぞろえは表の列定義そのもので、列組
（normal／benefit）は初期表示に入れる列の組を指す。保存が
無ければ列組どおりの列を出し、列の表示切り替えで品ぞろえの
中から足し引きできる。後から増えた列は保存済みの「隠す列」に
入っていないため表示側に倒れ、消えた列の保存値は無視する。
識別列（銘柄コード・銘柄名）は固定で隠せない。

サーバが初期描画の時点で Cookie を読み、隠す列を nth-child の
スタイルとして出す（表示後に列が消えるちらつきを避ける）。
切り替えの操作と保存の書き込みは base.html の共通スクリプトが
行い、ここでは読み取りと検証だけを持つ（ソート・フィルタ保存
と同じ方式）。列定義の正はこのモジュールで、テンプレートの
見出しはここから描く。行のセル順もこの定義の順に合わせる。
"""

from urllib.parse import unquote

# 銘柄一覧のモード（タブの並び順）。table_id はフィルタ・
# ソート・列表示の保存をモード別に分ける鍵で、column_mode は
# 初期表示の列組と列保存 Cookie の接尾辞。
STOCK_LIST_MODES = (
    dict(mode="holdings", label="保有", path="/stocks/holdings",
         table_id="holdings", column_mode="normal"),
    dict(mode="benefits", label="優待", path="/stocks/benefits",
         table_id="stock-benefits", column_mode="benefit"),
    dict(mode="candidates", label="購入候補",
         path="/stocks/candidates", table_id="candidates",
         column_mode="normal"),
    dict(mode="all", label="すべて", path="/stocks/all",
         table_id="stock-all", column_mode="normal"),
)
STOCK_LIST_MODE_MAP = {m["mode"]: m for m in STOCK_LIST_MODES}


def _col(key, label, modes, sort=None, num=False, fixed=False,
         css="", sort_type=None):
    return dict(key=key, label=label, modes=modes, sort=sort,
                num=num, fixed=fixed, css=css,
                sort_type=sort_type or ("num" if num else "str"))


# 保有・優待モードの列。保有は統合前の保有銘柄一覧の通常列組、
# 優待は同じ表の優待列組（旧マスタの一覧に現在値・権利確定月を
# 足した組）。優待更新日は行の右側で操作のすぐ左、保有の初期
# 表示には入れない。
HOLDING_COLUMNS = [
    _col("code", "銘柄コード", ("normal", "benefit"), sort="code",
         fixed=True),
    _col("name", "銘柄名", ("normal", "benefit"), sort="name",
         fixed=True, css="name-col"),
    _col("account", "口座", ("normal",), sort="account"),
    _col("broker", "証券会社", ("normal",), sort="broker"),
    _col("cur_price", "現在値", ("normal", "benefit"),
         sort="cur_price", num=True),
    _col("avg_price", "平均取得単価", ("normal",), sort="avg_price",
         num=True),
    _col("shares", "株数", ("normal",), sort="shares", num=True),
    _col("value", "評価額", ("normal",), sort="value", num=True),
    _col("pnl", "損益額", ("normal",), sort="pnl", num=True),
    _col("pnl_ratio", "損益率", ("normal",), sort="pnl_ratio",
         num=True),
    _col("y_buy", "取得利回り", ("normal",), sort="y_buy", num=True),
    _col("y_now", "配当利回り", ("normal", "benefit"), sort="y_now",
         num=True),
    _col("div_amt", "年間配当予想", ("normal",), sort="div_amt",
         num=True),
    _col("benefit_status", "優待", ("normal", "benefit"),
         sort="benefit_status"),
    _col("benefit_months", "権利確定月", ("benefit",),
         sort="benefit_months"),
    _col("benefit_desc", "優待内容", ("benefit",),
         sort="benefit_desc"),
    _col("benefit_value", "優待体感額", ("normal", "benefit"),
         sort="benefit", num=True),
    _col("yb_now", "優待込み利回り", ("normal", "benefit"),
         sort="yb_now", num=True),
    _col("policy", "方針", ("normal",), sort="policy"),
    _col("judgment_on", "判断日", ("normal",), sort="judgment_on"),
    _col("judgment_note", "判断メモ", ("normal",)),
    _col("funding", "売却候補", ("normal",), sort="funding"),
    _col("benefit_updated_on", "優待更新日", ("benefit",),
         sort="benefit_updated_on"),
    _col("ops", "操作", ("benefit",)),
]

# すべてモードの列。保有の通常列を土台に、現在値の直後へ
# 希望購入価格・優先度（購入候補側の既存キー）を足す。優待の
# 詳細列は品ぞろえに残し初期表示には入れない。操作列は置かない
# （優待の編集は優待モード、候補の編集・削除は購入候補モード）。
ALL_COLUMNS = (
    HOLDING_COLUMNS[:5]
    + [
        _col("target_price", "希望購入価格", ("normal",),
             sort="target_price", num=True),
        _col("priority", "優先度", ("normal",), sort="priority"),
    ]
    + [c for c in HOLDING_COLUMNS[5:] if c["key"] != "ops"]
)

# 購入候補モードの列。統合前の購入候補の通常列組（1株配当・
# 配当予想の開示日は表にも CSV にも入れない）。優待の詳細列は
# 品ぞろえに残し初期表示には入れない。
CANDIDATE_COLUMNS = [
    _col("code", "銘柄コード", ("normal", "benefit"), sort="code",
         fixed=True),
    _col("name", "銘柄名", ("normal", "benefit"), sort="name",
         fixed=True, css="name-col"),
    _col("benefit_status", "優待", ("normal", "benefit"),
         sort="benefit"),
    _col("close_price", "現在値", ("normal", "benefit"),
         sort="close_price", num=True),
    _col("change", "前日比", ("normal",), sort="change", num=True),
    _col("dividend_yield", "配当利回り", ("normal", "benefit"),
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
    _col("policy", "方針", ("normal", "benefit"), sort="policy"),
    _col("priority", "優先度", ("normal", "benefit"),
         sort="priority"),
    _col("memo", "メモ", ("normal",), sort="memo"),
    _col("target_price", "希望購入価格", ("normal",),
         sort="target_price", num=True),
    _col("judgment", "判断更新日", ("normal",), sort="judgment"),
    _col("benefit_updated_on", "優待更新日", ("benefit",),
         sort="benefit_updated_on"),
    _col("ops", "操作", ("normal", "benefit")),
]

MODE_COLUMNS = {
    "holdings": HOLDING_COLUMNS,
    "benefits": HOLDING_COLUMNS,
    "candidates": CANDIDATE_COLUMNS,
    "all": ALL_COLUMNS,
}


def hidden_column_keys(request, table_id, columns, column_mode):
    """初期描画で隠す列キーの集合。

    保存（columns_<表id>_<列組>）があればその「隠す列」を使い、
    無ければ列組に無い列を隠す。固定列は保存値でも隠さない。
    未知のキーは無視する。
    """
    raw = request.cookies.get(f"columns_{table_id}_{column_mode}")
    if raw is not None:
        raw = unquote(raw)
    known = {c["key"] for c in columns}
    fixed = {c["key"] for c in columns if c["fixed"]}
    if raw is None:
        hidden = {c["key"] for c in columns
                  if column_mode not in c["modes"]}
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


def list_view_context(request, mode):
    """テンプレートへ渡すモード・列・初期スタイル一式。"""
    meta = STOCK_LIST_MODE_MAP[mode]
    columns = MODE_COLUMNS[mode]
    hidden = hidden_column_keys(
        request, meta["table_id"], columns, meta["column_mode"])
    return dict(
        stock_mode=mode,
        stock_modes=STOCK_LIST_MODES,
        table_id=meta["table_id"],
        column_mode=meta["column_mode"],
        list_columns=columns,
        column_style=column_style(meta["table_id"], columns, hidden),
    )
