"""保有銘柄一覧のKPIカード（Issue #780）。

カードの品ぞろえ（全21枚）・表示／非表示・並び順・1行の表示
項目数の保存と、保有・投資信託・設定から各カードの値と補足を
組み立てる計算をここに集約する。保有銘柄一覧と設定画面の
KPIカード表は、同じ組み立て結果を使う（補足の出所を1つにする）。

保存は settings テーブルの1行（key = kpi_card_settings）にJSONで
持つ。保存に無いカード（後から追加されたカード）は末尾へ非表示で
足し、保存にあるが廃止されたカードは読み飛ばす。壊れた保存値は
既定（初期表示16枚、残り5枚を非表示、1行3項目）に倒す。

配当額の目標は年間配当予想（税引き前）だけを保存し、税引き後・
月あたりは換算で出す（1つの目標の3つの表し方）。
"""
import json

from app.formatting import fmt_pct, fmt_signed, fmt_yen, round_half_up
from app.settings import DEFAULT_TAX_RATE

SETTINGS_KEY = "kpi_card_settings"
DEFAULT_COLUMNS = 3
MIN_COLUMNS = 1
MAX_COLUMNS = 5

# 並びは合意したモックの順（資産・損益 → 配当・分配金・収入予想
# → 利回り → 優待）。default_visible は保存が無いときの初期表示。
# 保存済み設定がある場合は、保存に無いカードが末尾へ非表示で足る
# （merge_config）。help の文案は句点「。」の後ろで改行する
# （#937。読点では改行せず、末尾の句点の後ろに余分な改行は
# 作らない）。
CARD_DEFINITIONS = (
    dict(
        id="evaluation_total", name="評価額合計", default_visible=False,
        help="保有株 評価額合計と投資信託 評価額合計を合わせた金額"
             "です。\n現在値が取得できていない保有株は含まれません。"),
    dict(
        id="stock_evaluation_total", name="保有株 評価額合計",
        default_visible=True,
        help="保有している全銘柄について「現在値 × 保有株数」を"
             "合計した、今の時価での評価額です。"),
    dict(
        id="trust_evaluation_total", name="投資信託 評価額合計",
        default_visible=True,
        help="投資信託の表の評価額（保有口数 × 基準価額（1万口"
             "あたり）÷ 10,000）の合計です。\n基準価額は手入力か"
             "CSV取り込みで更新します。"),
    dict(
        id="profit_total", name="損益合計額", default_visible=True,
        help="保有株の損益額（現在値が取得できている銘柄）と投資信託"
             "の損益額の合計です。\n投資信託の損益額は、評価額 − "
             "保有口数×平均取得額÷10,000です。\n現在値が取得できて"
             "いない保有株は含まれません。"),
    dict(
        id="profit_rate_total", name="損益合計率", default_visible=False,
        help="保有株と投資信託を合わせた損益合計額を、取得額合計で"
             "割った割合です。\n計算：損益合計額 ÷ 取得額合計。\n"
             "現在値が取得できていない保有株は、損益額と取得額の"
             "どちらにも含めません。"),
    dict(
        id="stock_profit_amount", name="保有株 損益額",
        default_visible=True,
        help="保有株の損益額の合計です。\n計算：保有株 評価額合計 − "
             "保有株 取得額合計。\n現在値が取得できていない保有株は"
             "含まれません。\n投資信託は含みません。"),
    dict(
        id="stock_profit_rate", name="保有株 損益率",
        default_visible=True,
        help="保有株の損益額を、保有株の取得額合計で割った割合"
             "です。\n計算：保有株 損益額 ÷ 保有株 取得額合計。\n"
             "現在値が取得できていない保有株は、損益額と取得額の"
             "どちらにも含めません。\n投資信託は含みません。"),
    dict(
        id="trust_profit_amount", name="投資信託 損益額",
        default_visible=True,
        help="投資信託の損益額の合計です。\n計算：投資信託 評価額"
             "合計 − 投資信託 取得額合計。\n取得額は、保有口数×平均"
             "取得額÷10,000をファンドごとに四捨五入した合計です。\n"
             "保有株は含みません。"),
    dict(
        id="trust_profit_rate", name="投資信託 損益率",
        default_visible=True,
        help="投資信託の損益額を、投資信託の取得額合計で割った割合"
             "です。\n計算：投資信託 損益額 ÷ 投資信託 取得額合計。\n"
             "取得額は、保有口数×平均取得額÷10,000をファンドごとに"
             "四捨五入した合計です。\n保有株は含みません。"),
    dict(
        id="annual_dividend_before_tax",
        name="年間配当予想（税引き前）", default_visible=True,
        help="各銘柄の「1株配当（会社予想）× 保有株数」を合計した、"
             "1年分の配当の見込み額です。\n税金は引かれていない金額"
             "です。\n1株配当は会社予想です（出典：J-Quants、"
             "無料枠は12週間遅延のため、直近の修正開示は未反映の可能性が"
             "あります）。"),
    dict(
        id="annual_dividend_after_tax",
        name="年間配当予想（税引き後）", default_visible=False,
        help="年間配当予想（税引き前）から税金を引いた金額です。\n"
             "計算：年間配当予想（税引き前）×（1 − 税率）。\n税率は"
             "設定のKPI節で変更できます。\n実際の税額は口座区分などで"
             "変わるため、目安です。"),
    dict(
        id="monthly_dividend_after_tax",
        name="月あたり配当（税引き後）", default_visible=True,
        help="年間配当予想（税引き前）から税金を引いて、12か月で"
             "割った金額です。\n計算：年間配当予想 ×（1 − 税率）÷ 12。\n"
             "投資信託の分配金は含みません。\n税率は設定のKPI節で"
             "変更できます。"),
    dict(
        id="annual_distribution", name="年間分配金予想",
        default_visible=True,
        help="投資信託の表の分配金（毎月分配される額）の合計 × 12 "
             "です。\n受取・再投資のどちらも含みます。\n分配金の増減は"
             "見込んでいません。"),
    dict(
        id="monthly_distribution", name="月あたり分配金",
        default_visible=True,
        help="投資信託の表の分配金（毎月分配される額）の合計です。\n"
             "受取・再投資のどちらも含みます。\n分配金の増減は"
             "見込んでいません。"),
    dict(
        id="annual_income", name="年間収入予想",
        default_visible=True,
        help="年間配当予想（税引き後）と年間分配金予想を合わせた、"
             "1年分の収入の見込みです。\n配当は税引き後で足して"
             "います。\n分配金は受取・再投資のどちらも含みます。\n"
             "計算：年間配当予想（税引き後）＋年間分配金予想。"),
    dict(
        id="monthly_income", name="月あたり収入予想",
        default_visible=True,
        help="月あたり配当（税引き後）と月あたり分配金を合わせた、"
             "1か月あたりの収入の見込みです。\n配当は税引き後で"
             "足しています。\n分配金は受取・再投資のどちらも"
             "含みます。\n計算：月あたり配当（税引き後）＋"
             "月あたり分配金。"),
    dict(
        id="stock_dividend_yield", name="保有株 配当利回り",
        default_visible=True,
        help="「年間配当予想 ÷ 保有株 評価額合計」で求めた、保有株"
             "全体としての利回りです。\n投資信託は含みません。\n保有額が"
             "大きいほど効きます（加重平均）。"),
    dict(
        id="average_dividend_yield", name="平均配当利回り",
        default_visible=True,
        help="銘柄ごとに「1株配当 ÷ 現在値」で求めた利回りを、"
             "単純に平均したものです。\n保有額の大きい・小さいは考慮"
             "しません。\n今買うとした場合の利回りの目安です。"),
    dict(
        id="average_acquisition_yield", name="平均取得利回り",
        default_visible=True,
        help="銘柄ごとに「1株配当 ÷ 平均取得単価」で求めた利回りを、"
             "単純に平均したものです。\n自分が買った金額に対して、"
             "配当がどれだけ戻ってくるかを見る指標です。"),
    dict(
        id="benefit_value_total", name="優待体感額合計",
        default_visible=False,
        help="保有銘柄の優待について、配当・優待マスタに入力した"
             "体感額を銘柄ごとに合計した金額です。\n同じ銘柄を複数"
             "口座で持っていても1回だけ数えます。\n体感額が未入力の"
             "優待は含まれません。"),
    dict(
        id="stock_benefit_yield", name="保有株 優待込み利回り",
        default_visible=False,
        help="年間配当予想と優待体感額合計を合わせ、保有株 評価額"
             "合計で割った利回りです。\n計算：（年間配当予想＋優待"
             "体感額合計）÷ 保有株 評価額合計。\n投資信託は含みません。\n"
             "体感額が未入力の優待がある分だけ小さく出ます。"),
)
_DEFINITIONS_BY_ID = {c["id"]: c for c in CARD_DEFINITIONS}


def default_config():
    return {
        "columns": DEFAULT_COLUMNS,
        "cards": [
            {"id": c["id"], "visible": c["default_visible"]}
            for c in CARD_DEFINITIONS
        ],
    }


def _columns_or_default(value):
    if isinstance(value, bool) or not isinstance(value, int):
        return DEFAULT_COLUMNS
    if MIN_COLUMNS <= value <= MAX_COLUMNS:
        return value
    return DEFAULT_COLUMNS


def merge_config(stored):
    """保存値を現行のカード定義へ寄せる。

    保存に無いカードは末尾へ非表示で足し、未知のカードと重複は
    読み飛ばす。形が壊れていれば既定に倒す。
    """
    if not isinstance(stored, dict)             or not isinstance(stored.get("cards"), list):
        return default_config()
    cards = []
    seen = set()
    for entry in stored["cards"]:
        if not isinstance(entry, dict):
            continue
        card_id = entry.get("id")
        if card_id not in _DEFINITIONS_BY_ID or card_id in seen:
            continue
        seen.add(card_id)
        cards.append({"id": card_id,
                      "visible": bool(entry.get("visible"))})
    for definition in CARD_DEFINITIONS:
        if definition["id"] not in seen:
            cards.append({"id": definition["id"], "visible": False})
    return {"columns": _columns_or_default(stored.get("columns")),
            "cards": cards}


def load_config(conn):
    row = conn.execute(
        "SELECT value FROM settings WHERE key = %s", (SETTINGS_KEY,)
    ).fetchone()
    if row is None:
        return default_config()
    try:
        stored = json.loads(row["value"])
    except (TypeError, ValueError):
        return default_config()
    return merge_config(stored)


def save_config(conn, columns, cards):
    """全カード分の表示／非表示と並び順、1行の項目数を保存する。

    カードは全21枚をちょうど1回ずつ含むこと。欠け・重複・未知の
    カードは ValueError（呼び出し側が422にする）。
    """
    ids = [c["id"] for c in cards]
    if len(ids) != len(set(ids)):
        raise ValueError("KPIカードが重複しています")
    unknown = [i for i in ids if i not in _DEFINITIONS_BY_ID]
    if unknown:
        raise ValueError("知らないKPIカードです: " + "、".join(unknown))
    missing = [c["id"] for c in CARD_DEFINITIONS if c["id"] not in ids]
    if missing:
        raise ValueError("KPIカードが不足しています: " + "、".join(missing))
    config = {
        "columns": columns,
        "cards": [{"id": c["id"], "visible": bool(c["visible"])}
                  for c in cards],
    }
    conn.execute(
        "INSERT INTO settings(key, value) VALUES (%s, %s)"
        " ON CONFLICT(key) DO UPDATE SET value = EXCLUDED.value",
        (SETTINGS_KEY, json.dumps(config)),
    )
    return config


def _average_and_excluded(values):
    values = list(values)
    vals = [v for v in values if v is not None]
    avg = sum(vals) / len(vals) if vals else None
    return avg, len(values) - len(vals)


def _target_supplement(value, target, target_text):
    if not target or target <= 0:
        return "目標未設定"
    if value is None:
        return f"目標 {target_text}（達成率 ―）"
    return f"目標 {target_text}（達成率 {value / target * 100:.1f}%）"


def _yen(value):
    # カードの金額は円単位に丸めて出す（税引き後の換算などで
    # 小数が出るため）。
    rounded = int(value + 0.5) if value >= 0 else -int(-value + 0.5)
    return "¥" + fmt_yen(rounded)


def _signed_yen(value):
    rounded = int(value + 0.5) if value >= 0 else -int(-value + 0.5)
    return "¥" + fmt_signed(rounded)


def _profit_rate(profit, acquisition):
    return profit / acquisition if acquisition else None


def _signed_pct1(rate):
    if rate is None:
        return "―"
    sign = "+" if rate > 0 else ""
    return f"{sign}{rate * 100:.1f}%"


def build_cards(items, trust_view, settings, config):
    """カードの値・補足を組み立て、設定の並び順で返す。

    items は保有行（現在値・損益・配当・利回り・優待を含む）、
    trust_view は list_investment_trusts の戻り、settings は
    get_settings の数値設定。戻りは (cards, notes) で、notes は
    平均利回りから除外された保有の注記（表示中のカード分だけ）。
    """
    tax = settings.get("tax_rate", DEFAULT_TAX_RATE)
    priced = [i for i in items if i["value"] is not None]
    missing_price = len(items) - len(priced)
    excluded_note = (
        f"（現在値未取得 {missing_price}件を除く）" if missing_price
        else "")
    stock_value = sum(i["value"] for i in priced)
    trust_value = trust_view["evaluation_total_yen"]
    stock_pnl = sum(i["pnl"] for i in priced)
    trust_pnl = trust_view["profit_total_yen"]
    profit_total = stock_pnl + trust_pnl
    # 取得額は損益と同じ対象範囲にそろえる（現在値が無い保有は
    # 損益にも取得額にも含めない）。投資信託の取得額は
    # 評価額 − 損益で、損益の丸めとそろえる。
    stock_acquisition = sum(
        float(i["avg_price"]) * i["shares"] for i in priced)
    trust_acquisition = trust_value - trust_pnl
    acquisition_total = stock_acquisition + trust_acquisition
    profit_rate = _profit_rate(profit_total, acquisition_total)
    stock_profit_rate = _profit_rate(stock_pnl, stock_acquisition)
    trust_profit_rate = _profit_rate(trust_pnl, trust_acquisition)
    annual_div = sum(i["div_amt"] for i in items)
    annual_after = annual_div * (1 - tax)
    monthly_div = annual_after / 12
    annual_distribution = trust_view["annual_distribution_yen"]
    # 月あたり分配金は分配金欄の合計（空は0円、受取／再投資を
    # 区別しない）。補足の件数は分配金があるファンドの数。
    monthly_distribution = sum(
        i.get("monthly_distribution_yen") or 0
        for i in trust_view["items"])
    distribution_count = sum(
        1 for i in trust_view["items"]
        if (i.get("monthly_distribution_yen") or 0) > 0)
    annual_income = annual_after + annual_distribution
    monthly_income = monthly_div + monthly_distribution
    avg_y_now, avg_y_now_excluded = _average_and_excluded(
        i["y_now"] for i in items)
    avg_y_buy, avg_y_buy_excluded = _average_and_excluded(
        i["y_buy"] for i in items)
    div_yield = annual_div / stock_value if stock_value else None

    # 優待体感額は銘柄単位で1回だけ数える。数えるのは優待「あり」
    # の銘柄で、体感額が未入力の分は合計に含めず件数で示す。
    benefit_by_code = {}
    for i in items:
        if i.get("benefit_status") == "あり":
            benefit_by_code[i["code"]] = i.get("benefit_value")
    benefit_input = {
        code: float(v) for code, v in benefit_by_code.items()
        if v is not None}
    benefit_total = sum(benefit_input.values())
    benefit_yield = (
        (annual_div + benefit_total) / stock_value
        if stock_value else None)

    target_div = settings.get("target_dividend_total") or 0
    target_after = round_half_up(target_div * (1 - tax))
    target_monthly = round_half_up(target_after / 12)
    target_yield = settings.get("target_yield_portfolio", 0.04)
    target_y_now = settings.get("target_yield_now") or 0
    target_y_buy = settings.get("target_yield_buy") or 0

    def yen_target(value, target):
        return _target_supplement(value, target, _yen(target))

    def pct_target(value, target):
        return _target_supplement(
            value, target, f"{target * 100:.2f}%")

    values = {
        "evaluation_total": (
            _yen(stock_value + trust_value),
            "保有株＋投資信託" + excluded_note, "", None, None),
        "stock_evaluation_total": (
            _yen(stock_value), f"保有 {len(items)}件", "", None, None),
        "trust_evaluation_total": (
            _yen(trust_value),
            f"{len(trust_view['items'])}ファンド", "", None, None),
        "profit_total": (
            _signed_yen(profit_total),
            "保有株＋投資信託" + excluded_note,
            "pos" if profit_total >= 0 else "neg", None, None),
        "profit_rate_total": (
            _signed_pct1(profit_rate),
            f"取得額合計 {_yen(acquisition_total)}" + excluded_note,
            "" if profit_rate is None
            else ("pos" if profit_rate >= 0 else "neg"), None, None),
        "stock_profit_amount": (
            _signed_yen(stock_pnl),
            f"保有 {len(items)}件" + excluded_note,
            "pos" if stock_pnl >= 0 else "neg", None, None),
        "stock_profit_rate": (
            _signed_pct1(stock_profit_rate),
            f"取得額 {_yen(stock_acquisition)}" + excluded_note,
            "" if stock_profit_rate is None
            else ("pos" if stock_profit_rate >= 0 else "neg"),
            None, None),
        "trust_profit_amount": (
            _signed_yen(trust_pnl),
            f"{len(trust_view['items'])}ファンド",
            "pos" if trust_pnl >= 0 else "neg", None, None),
        "trust_profit_rate": (
            _signed_pct1(trust_profit_rate),
            f"取得額 {_yen(trust_acquisition)}",
            "" if trust_profit_rate is None
            else ("pos" if trust_profit_rate >= 0 else "neg"),
            None, None),
        "annual_dividend_before_tax": (
            _yen(annual_div), yen_target(annual_div, target_div), "",
            annual_div, "yen"),
        "annual_dividend_after_tax": (
            _yen(annual_after),
            yen_target(annual_after, target_after), "",
            annual_after, "yen"),
        "monthly_dividend_after_tax": (
            _yen(monthly_div),
            yen_target(monthly_div, target_monthly), "",
            monthly_div, "yen"),
        "annual_distribution": (
            _yen(annual_distribution),
            f"月あたり {_yen(monthly_distribution)}", "", None, None),
        "monthly_distribution": (
            _yen(monthly_distribution),
            f"分配金あり {distribution_count}／"
            f"{len(trust_view['items'])} ファンド", "", None, None),
        "annual_income": (
            _yen(annual_income),
            f"配当（税引き後） {_yen(annual_after)}＋"
            f"分配金 {_yen(annual_distribution)}", "", None, None),
        "monthly_income": (
            _yen(monthly_income),
            f"配当（税引き後） {_yen(monthly_div)}＋"
            f"分配金 {_yen(monthly_distribution)}", "", None, None),
        "stock_dividend_yield": (
            fmt_pct(div_yield), pct_target(div_yield, target_yield), "",
            div_yield, "pct"),
        "average_dividend_yield": (
            fmt_pct(avg_y_now), pct_target(avg_y_now, target_y_now), "",
            avg_y_now, "pct"),
        "average_acquisition_yield": (
            fmt_pct(avg_y_buy), pct_target(avg_y_buy, target_y_buy), "",
            avg_y_buy, "pct"),
        "benefit_value_total": (
            _yen(benefit_total),
            f"体感額の入力済み {len(benefit_input)}／"
            f"優待あり {len(benefit_by_code)}銘柄", "", None, None),
        "stock_benefit_yield": (
            fmt_pct(benefit_yield),
            "（年間配当予想＋優待体感額）÷ 保有株評価額", "", None, None),
    }
    cards = []
    for entry in config["cards"]:
        definition = _DEFINITIONS_BY_ID[entry["id"]]
        (value_text, supplement, value_class,
         value_num, target_kind) = values[entry["id"]]
        cards.append({
            "id": entry["id"],
            "name": definition["name"],
            "help": definition["help"],
            "visible": entry["visible"],
            "value_text": value_text,
            "supplement": supplement,
            "value_class": value_class,
            # 設定画面で目標入力に合わせて補足の達成率をその場で
            # 出し直すための生の値と目標の種類（目標が無いカードは
            # target_kind が None）。
            "value_num": value_num,
            "target_kind": target_kind,
        })
    visible_ids = {c["id"] for c in cards if c["visible"]}
    notes = []
    if avg_y_now_excluded and "average_dividend_yield" in visible_ids:
        notes.append(
            "現在値または配当予想がないため、平均配当利回りに"
            f"含まれていない保有が{avg_y_now_excluded}件あります。")
    if avg_y_buy_excluded and "average_acquisition_yield" in visible_ids:
        notes.append(
            "平均取得単価または配当予想がないため、平均取得利回りに"
            f"含まれていない保有が{avg_y_buy_excluded}件あります。")
    return cards, notes
