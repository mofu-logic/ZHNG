"""資産推移グラフの試算計算（Issue #860）。

計算は合意済みモックのとおり。試算は100歳まで固定で、資産が
マイナスになっても止めない。費用の上昇率は「生活費・住居費・
個別費用」と「税・社会保険」の2区分（一度だけの費用も前者）。
運用利回りは「運用資産＋現金資産－維持する現金枠」と
「年金資産」の2区分で、維持する現金枠以下の分には運用益を
付けない。確定拠出年金・iDeCoを含む年金資産は65歳で運用資産・
現金資産側へ組み入れる。公的年金は資産に含めず、受給開始年齢
から、65歳時点の受給見込額（円／月）に繰上げ・繰下げ調整を
掛けた額を年間収入とする（Issue #865・#887）。調整率は
月当たりで、繰上げは1か月あたり0.4%減額、繰下げは1か月
あたり0.7%増額。掛け金は終了年齢まで積む。住居費・個別費用はタイプと年数で年ごとに
展開し、未完成行は計算に含めない。

組み合わせの保存と表示の組み立ては asset_trend_combinations が
持つ。
"""
from decimal import ROUND_HALF_UP, Decimal


def public_pension_annual_yen(monthly_yen, pension_start_age):
    """調整後の公的年金の年間収入（整数円）を返す。

    monthly_yen は65歳時点の受給見込額（円／月）。調整率は
    月当たりで、繰上げは65歳より1か月早いごとに0.4%減額、
    繰下げは1か月遅いごとに0.7%増額する。受給開始年齢は
    歳単位のため、65歳との差を月数に換算して掛ける
    （60歳は60か月早いため24%減、75歳は120か月遅いため
    84%増）。年間収入は月額×12×調整係数で、円未満は
    四捨五入する。
    """
    months = (pension_start_age - 65) * 12
    if months < 0:
        factor = 1 + Decimal("0.004") * months
    else:
        factor = 1 + Decimal("0.007") * months
    annual = Decimal(monthly_yen) * 12 * factor
    return int(annual.quantize(Decimal("1"),
                                rounding=ROUND_HALF_UP))


def annual_yen(amount_yen, period):
    """金額を年額へ換算する（月額は12倍）。"""
    return amount_yen * 12 if period == "monthly" else amount_yen


def _housing_complete(item):
    if not (item.get("name") or "").strip():
        return False
    if item.get("item_type") is None or item.get("years") is None \
            or item.get("amount_yen") is None:
        return False
    if item["item_type"] in ("until", "from") \
            and item.get("period") is None:
        return False
    return True


def housing_expense_yen(items, year_index):
    """住居費・個別費用の year_index 年目（1年目=1）の年額。

    タイプと年数で展開する。定期的は間隔どおり（10年に一度なら
    10年目・20年目…）、期間限定はその年目まで、将来開始はその
    年目以降、一度だけはその年目に全額。未完成行は含めない。
    """
    total = 0
    for item in items:
        if not _housing_complete(item):
            continue
        amount = item["amount_yen"]
        years = item["years"]
        if item["item_type"] == "periodic":
            if year_index % years == 0:
                total += amount
        elif item["item_type"] == "until":
            if year_index <= years:
                total += annual_yen(amount, item["period"])
        elif item["item_type"] == "from":
            if year_index >= years:
                total += annual_yen(amount, item["period"])
        elif item["item_type"] == "once":
            if year_index == years:
                total += amount
    return total


def simulate(asset, living_annual_yen, housing_items,
             tax_annual_yen, assumptions):
    """1組み合わせ分の年次推移（開始年齢から100歳まで）を返す。

    asset は operating_yen／cash_yen／pension_assets_yen／
    monthly_contribution_yen／public_pension_monthly_yen を持つ。
    総資産はその年齢の初めの値、年間出費はその1年分とする。
    """
    main = float(asset["operating_yen"] + asset["cash_yen"])
    pension_assets = float(asset["pension_assets_yen"])
    start_age = assumptions["start_age"]
    rows = []
    for age in range(start_age, 101):
        year_index = age - start_age + 1
        if age >= 65 and pension_assets != 0:
            main += pension_assets
            pension_assets = 0.0
        expense = (
            (living_annual_yen
             + housing_expense_yen(housing_items, year_index))
            * (1 + assumptions[
                "inflation_living_housing_percent"] / 100)
            ** (year_index - 1)
            + tax_annual_yen
            * (1 + assumptions["inflation_tax_percent"] / 100)
            ** (year_index - 1)
        )
        pension_income = (
            float(public_pension_annual_yen(
                asset["public_pension_monthly_yen"],
                assumptions["pension_start_age"]))
            if age >= assumptions["pension_start_age"] else 0.0)
        rows.append({
            "age": age,
            "year_index": year_index,
            "expense_yen": expense,
            "pension_income_yen": pension_income,
            "total_yen": main + pension_assets,
        })
        if age == 100:
            break
        main -= expense - pension_income
        if age <= assumptions["contribution_end_age"]:
            contribution = asset["monthly_contribution_yen"] * 12
            if age < 65:
                pension_assets += contribution
            else:
                main += contribution
        yield_base = max(
            main - assumptions["cash_reserve_yen"], 0.0)
        main += yield_base * assumptions["yield_main_percent"] / 100
        if pension_assets > 0:
            pension_assets *= (
                1 + assumptions["yield_pension_percent"] / 100)
    return rows


