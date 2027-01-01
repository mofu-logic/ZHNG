"""資産推移グラフの組み合わせの保存と表示組み立て。

保存した資産と費用と年間収入の組み合わせから、100歳までの
総資産の推移を描く（Issue #860、ADR 045）。組み合わせは、
資産／年間収入／生活費／住居費・個別費用／税・社会保険の
保存済みへの参照（未選択は「現在の○○」）と、試算の前提を
組み合わせごとに持つ。配当・分配金の上昇率は前提の運用側に
持ち、資産と収入画面の表示用上昇率とは連動しない
（Issue #1008）。保存済み
の内容は複製せず参照のまま使うため、上書き保存は次回表示で
反映され、削除された保存を選んでいた組み合わせは「現在の○○」
へ戻して知らせる。試算計算そのものは asset_trend が持つ。
"""
from app.config import INDUSTRY_PALETTE
from app.core import assets as assets_core
from app.core import expenses as expenses_core
from app.core.asset_trend import annual_yen, simulate
from app.core import incomes as incomes_core
from app.core.saved_asset_states import CURRENT_ASSET_NAME
from app.core.saved_expense_states import current_name
from app.core.saved_income_states import CURRENT_INCOME_NAME

MAX_COMBINATIONS = 5
# 線の破線パターンはモックの5本分。色は DESIGN.md の
# chart-palette（config.INDUSTRY_PALETTE が追随する実装）の
# 中から色相の離れた5色（6・8・5・9・7番目、緑／錆／青緑／
# 紫／琥珀）を組み合わせの並び順に割り当てる（Issue #866、
# 案A「既存パレットの間引き」）。先頭は当初3番目の青、次に
# 1番目の紺だったが、紺だけが他の系列色より暗く浮いて見えた
# ため案Bの6番目の緑へ変えた（Issue #897）。この画面では＋の
# 数値に色を付けないため、緑でも符号の意味とは混ざらない。
# 琥珀は attention トークンと同値だが、ここでは chart-palette
# の定義として選ぶ。色はグラフ線・線見本・凡例・カード内併記・
# 年次推移表の列・見出し横ラベルで共通。
_COLORS = tuple(
    INDUSTRY_PALETTE[position - 1]
    for position in (6, 8, 5, 9, 7))
_DASHES = ("", "8 6", "14 5 3 5", "2 5", "18 6")
_EDITING_KEY = "asset_trend_editing_combination_id"

# 組み合わせの選択欄（保存済みへの参照）。分類と表示名を持つ。
_SELECTIONS = (
    ("asset_state_id", "asset", CURRENT_ASSET_NAME),
    ("income_state_id", "income", CURRENT_INCOME_NAME),
    ("living_expense_state_id", "living_expenses",
     current_name("living_expenses")),
    ("housing_expense_state_id", "housing_individual",
     current_name("housing_individual")),
    ("tax_expense_state_id", "tax_social_insurance",
     current_name("tax_social_insurance")),
)
_COMBO_COLUMNS = (
    "name", "is_visible", "asset_state_id", "income_state_id",
    "living_expense_state_id", "housing_expense_state_id",
    "tax_expense_state_id", "start_age", "yield_main_percent",
    "yield_pension_percent", "cash_reserve_yen",
    "inflation_living_housing_percent", "inflation_tax_percent",
    "pension_start_age", "contribution_end_age",
    "dividend_growth_percent", "distribution_growth_percent",
)
# 初回だけ用意する組み合わせ（モックの初期表示）。選択はすべて
# 「現在の○○」で、運用利回りだけが違う2本を両方表示する。
_DEFAULT_COMBINATIONS = (
    {"name": "組み合わせ1", "yield_main_percent": 3.0,
     "yield_pension_percent": 2.0},
    {"name": "組み合わせ2", "yield_main_percent": 0.5,
     "yield_pension_percent": 0.5},
)
_DEFAULT_ASSUMPTIONS = {
    "start_age": 55,
    "cash_reserve_yen": 3_000_000,
    "inflation_living_housing_percent": 1.0,
    "inflation_tax_percent": 0.5,
    "pension_start_age": 65,
    "contribution_end_age": 60,
    # 配当・分配金の上昇率の初期値は0%（Issue #1008）。
    "dividend_growth_percent": 0.0,
    "distribution_growth_percent": 0.0,
}


class CombinationNotFound(Exception):
    """指定した組み合わせが無い。"""


class CombinationValidationError(Exception):
    """利用者に理由を示して拒否する入力。"""


class CombinationConflictError(Exception):
    """最大数・最小数に触れる操作。"""


def _ensure_combinations(conn):
    """組み合わせが無いときだけ、モックの初期2本を用意する。"""
    count = conn.execute(
        "SELECT count(*) AS n FROM asset_trend_combinations"
    ).fetchone()["n"]
    if count:
        return
    for order, default in enumerate(_DEFAULT_COMBINATIONS, start=1):
        values = {**_DEFAULT_ASSUMPTIONS, **default,
                  "is_visible": True, "sort_order": order}
        columns = ", ".join(values)
        marks = ", ".join(["%s"] * len(values))
        conn.execute(
            f"INSERT INTO asset_trend_combinations({columns})"
            f" VALUES ({marks})",
            tuple(values.values()),
        )
    conn.commit()


def _combinations(conn):
    rows = conn.execute(
        "SELECT * FROM asset_trend_combinations"
        " ORDER BY sort_order, id"
    ).fetchall()
    return [dict(row) for row in rows]


def _saved_options(conn):
    assets = conn.execute(
        "SELECT id, name FROM saved_asset_states ORDER BY id"
    ).fetchall()
    expenses = conn.execute(
        "SELECT id, category, name FROM saved_expense_states"
        " ORDER BY id"
    ).fetchall()
    incomes = conn.execute(
        "SELECT id, name FROM saved_income_states ORDER BY id"
    ).fetchall()
    options = {"asset": [dict(row) for row in assets],
               "income": [dict(row) for row in incomes]}
    for category in expenses_core.CATEGORY_KEYS:
        options[category] = [
            {"id": row["id"], "name": row["name"]}
            for row in expenses if row["category"] == category
        ]
    return options


def _resolve_fallbacks(conn, combos, options):
    """削除された保存を選んでいた組み合わせを現在の○○へ戻す。

    戻した分はDBへも反映し、知らせ文の一覧を返す（次回表示では
    知らせは出ない）。
    """
    notices = []
    valid = {
        key: {option["id"] for option in options[key]}
        for _, key, _ in _SELECTIONS
    }
    for combo in combos:
        for column, key, current in _SELECTIONS:
            selected = combo[column]
            if selected is not None and selected not in valid[key]:
                conn.execute(
                    f"UPDATE asset_trend_combinations"
                    f" SET {column} = NULL WHERE id = %s",
                    (combo["id"],),
                )
                combo[column] = None
                notices.append(
                    f"「{combo['name']}」で選んでいた保存済みが"
                    f"削除されていたため、「{current}」に戻しました。")
    if notices:
        conn.commit()
    return notices


def _editing_id(conn, combos):
    row = conn.execute(
        "SELECT value FROM settings WHERE key = %s", (_EDITING_KEY,)
    ).fetchone()
    if row is not None:
        try:
            editing = int(row["value"])
        except ValueError:
            editing = None
        if any(c["id"] == editing for c in combos):
            return editing
    return combos[0]["id"]


def _asset_input(conn, state_id):
    if state_id is None:
        assets_core.ensure_defaults(conn)
        rows = conn.execute(
            "SELECT category, kind, amount_yen,"
            " monthly_contribution_yen FROM asset_items"
        ).fetchall()
    else:
        rows = conn.execute(
            "SELECT category, kind, amount_yen,"
            " monthly_contribution_yen"
            " FROM saved_asset_state_items WHERE state_id = %s",
            (state_id,),
        ).fetchall()
    pension = [r for r in rows if r["category"] == "pension"
               and r["kind"] != "public_pension"]
    return {
        "operating_yen": sum(
            r["amount_yen"] for r in rows
            if r["category"] == "investing"),
        "cash_yen": sum(
            r["amount_yen"] for r in rows
            if r["category"] == "cash"),
        "pension_assets_yen": sum(r["amount_yen"] for r in pension),
        "monthly_contribution_yen": sum(
            r["monthly_contribution_yen"] or 0 for r in pension),
        # 公的年金は月額（円／月）で保存する（Issue #865）。
        # 年間収入への換算（繰上げ・繰下げ調整込み）は試算側で行う。
        "public_pension_monthly_yen": sum(
            r["amount_yen"] for r in rows
            if r["kind"] == "public_pension"),
    }


def _expense_items(conn, category, state_id):
    if state_id is None:
        expenses_core.ensure_defaults(conn)
        rows = conn.execute(
            "SELECT name, amount_yen, period, item_type, years"
            " FROM expense_items WHERE category = %s",
            (category,),
        ).fetchall()
    else:
        rows = conn.execute(
            "SELECT name, amount_yen, period, item_type, years"
            " FROM saved_expense_state_items WHERE state_id = %s",
            (state_id,),
        ).fetchall()
    return [dict(row) for row in rows]


def _income_items(conn, state_id):
    if state_id is None:
        incomes_core.ensure_defaults(conn)
        rows = conn.execute(
            "SELECT kind, name, amount_yen, period, item_type, years"
            " FROM income_items"
        ).fetchall()
    else:
        rows = conn.execute(
            "SELECT kind, name, amount_yen, period, item_type, years"
            " FROM saved_income_state_items WHERE state_id = %s",
            (state_id,),
        ).fetchall()
    return [dict(row) for row in rows]


def _annual_total(items):
    return sum(annual_yen(i["amount_yen"], i["period"])
               for i in items)


def _simulate_combo(conn, combo, cache):
    def asset_input(state_id):
        if ("asset", state_id) not in cache:
            cache[("asset", state_id)] = _asset_input(conn, state_id)
        return cache[("asset", state_id)]

    def expense_items(category, state_id):
        if (category, state_id) not in cache:
            cache[(category, state_id)] = _expense_items(
                conn, category, state_id)
        return cache[(category, state_id)]

    asset = asset_input(combo["asset_state_id"])
    living = expense_items(
        "living_expenses", combo["living_expense_state_id"])
    housing = expense_items(
        "housing_individual", combo["housing_expense_state_id"])
    tax = expense_items(
        "tax_social_insurance", combo["tax_expense_state_id"])
    income_key = ("income", combo["income_state_id"])
    if income_key not in cache:
        cache[income_key] = _income_items(
            conn, combo["income_state_id"])
    return simulate(asset, _annual_total(living), housing,
                    _annual_total(tax), combo,
                    income_items=cache[income_key])


def _selection_label(combo, options):
    labels = []
    for column, key, current in _SELECTIONS:
        selected = combo[column]
        label = current
        if selected is not None:
            label = next(o["name"] for o in options[key]
                         if o["id"] == selected)
        labels.append(label)
    reserve = f"{int(combo['cash_reserve_yen'] / 10_000 + 0.5):,}"
    return (
        f"{combo['name']}：" + "／".join(labels)
        + f"／運用利回り 年率{combo['yield_main_percent']:.1f}%"
        f"（年金資産 年率{combo['yield_pension_percent']:.1f}%）"
        f"／維持する現金枠 {reserve}万円")


def _style(index):
    return {"color": _COLORS[index % len(_COLORS)],
            "dash": _DASHES[index % len(_DASHES)]}


def _summary(rows):
    by_age = {row["age"]: row["total_yen"] for row in rows}
    deplete = next(
        (row["age"] for row in rows if row["total_yen"] <= 0), None)
    return {
        "start": rows[0]["total_yen"],
        "at65": by_age.get(65),
        "at100": by_age.get(100),
        "deplete": deplete,
    }


_KPI_METRICS = (
    ("start", "開始時総資産", "公的年金は含みません", True),
    ("at65", "65歳時点の総資産", None, True),
    ("at100", "100歳時点の総資産", None, True),
    ("deplete", "資産が尽きる年齢", None, False),
)


def _kpis(visible):
    kpis = []
    for key, label, sub, money in _KPI_METRICS:
        lines = []
        for entry in visible:
            value = entry["summary"][key]
            lines.append({
                "combination_id": entry["combo"]["id"],
                "name": entry["combo"]["name"],
                **entry["style"],
                "value": value,
                "is_negative": (
                    value is not None and value < 0 if money
                    else value is not None),
            })
        kpis.append({"key": key, "label": label, "sub": sub,
                     "lines": lines})
    return kpis


def _table_rows(editing_rows, visible):
    rows = []
    for row in editing_rows:
        if (row["year_index"] - 1) % 5 != 0 and row["age"] != 100:
            continue
        totals = []
        for entry in visible:
            match = next(
                (r for r in entry["rows"] if r["age"] == row["age"]),
                None)
            totals.append({
                "combination_id": entry["combo"]["id"],
                "name": entry["combo"]["name"],
                "total_yen": match["total_yen"] if match else None,
            })
        rows.append({
            "age": row["age"],
            "year_index": row["year_index"],
            "expense_yen": row["expense_yen"],
            "pension_income_yen": row["pension_income_yen"],
            "annual_income_yen": row["annual_income_yen"],
            "totals": totals,
        })
    return rows


def trend_view(conn, draft=None):
    """画面とAPI共通の表示（組み合わせ・系列・カード・表）を返す。

    draft（{"combination_id": ..., 値...}、Issue #880）がある
    ときは、その組み合わせだけ下書きの値で系列・カード・年次表を
    組み立てる（プレビュー）。組み合わせ一覧は保存済みのまま返し、
    下書きは保存しない。
    """
    _ensure_combinations(conn)
    combos = _combinations(conn)
    options = _saved_options(conn)
    notices = _resolve_fallbacks(conn, combos, options)
    editing_id = _editing_id(conn, combos)
    effective = combos
    if draft is not None:
        effective = [
            {**combo, **{key: draft[key] for key in _COMBO_COLUMNS}}
            if combo["id"] == draft["combination_id"] else combo
            for combo in combos
        ]
    simulated = {}
    visible = []
    cache = {}
    for index, combo in enumerate(effective):
        rows = _simulate_combo(conn, combo, cache)
        simulated[combo["id"]] = rows
        if combo["is_visible"]:
            visible.append({
                "combo": combo, "rows": rows,
                "style": _style(index), "summary": _summary(rows),
            })
    editing_rows = simulated[editing_id]
    return {
        "combinations": [
            {**{key: combo[key] for key in ("id", *_COMBO_COLUMNS)},
             **_style(index)}
            for index, combo in enumerate(combos)
        ],
        "editing_combination_id": editing_id,
        "options": options,
        "notices": notices,
        "series": [{
            "combination_id": entry["combo"]["id"],
            "name": entry["combo"]["name"],
            "label": _selection_label(entry["combo"], options),
            **entry["style"],
            "rows": entry["rows"],
        } for entry in visible],
        "editing_rows": editing_rows,
        "kpis": _kpis(visible),
        "table_rows": _table_rows(editing_rows, visible),
    }


def _validate_selections(conn, values):
    options = _saved_options(conn)
    for column, key, current in _SELECTIONS:
        selected = values[column]
        if selected is not None and selected not in {
                o["id"] for o in options[key]}:
            raise CombinationValidationError(
                f"選んだ保存済みが登録されていません。"
                f"「{current}」か、保存済みの中から選び直してください。")


def _validate_name_unique(combos, name, exclude_id=None):
    """名前の重複をアプリ側で止める（Issue #880）。

    既存データに重複があっても移行で壊さないため、DB制約は
    付けず、保存・追加のときにだけ検証する。
    """
    if any(c["name"] == name and c["id"] != exclude_id
           for c in combos):
        raise CombinationValidationError(
            f"「{name}」はすでに使われています。"
            "別の名前を入力してください。")


def _validate_some_visible(combos, overrides):
    """実効表示（下書き込み）で1つ以上表示が残るか確かめる。"""
    if not any(overrides.get(c["id"], c["is_visible"])
               for c in combos):
        raise CombinationValidationError(
            "グラフに表示する組み合わせが1つも無くなります。"
            "表示する組み合わせを1つ以上残してください。")


def preview_combination(conn, draft):
    """下書きの前提で表示を組み立てる（保存しない、Issue #880）。"""
    _ensure_combinations(conn)
    combos = _combinations(conn)
    if not any(c["id"] == draft["combination_id"] for c in combos):
        raise CombinationNotFound(draft["combination_id"])
    _validate_selections(conn, draft)
    _validate_some_visible(
        combos, {draft["combination_id"]: draft["is_visible"]})
    return trend_view(conn, draft=draft)


def set_visibility(conn, combination_id, is_visible, draft=None):
    """編集中でない組み合わせの表示フラグだけ即時保存する。

    全部非表示の判定は下書き込みの実効表示で行い、返る表示も
    下書きのプレビューを保つ（Issue #880）。
    """
    _ensure_combinations(conn)
    combos = _combinations(conn)
    if not any(c["id"] == combination_id for c in combos):
        raise CombinationNotFound(combination_id)
    if draft is not None:
        if not any(c["id"] == draft["combination_id"]
                   for c in combos):
            raise CombinationNotFound(draft["combination_id"])
        _validate_selections(conn, draft)
    overrides = {combination_id: is_visible}
    if draft is not None:
        # 下書きの表示が実効表示。対象が下書きの組み合わせでも
        # プレビューでは下書きが勝つ。
        overrides[draft["combination_id"]] = draft["is_visible"]
    _validate_some_visible(combos, overrides)
    conn.execute(
        "UPDATE asset_trend_combinations SET is_visible = %s"
        " WHERE id = %s",
        (is_visible, combination_id),
    )
    conn.commit()
    return trend_view(conn, draft=draft)


def update_combination(conn, combination_id, values):
    """組み合わせの名前・選択・前提・表示フラグを更新する。"""
    _ensure_combinations(conn)
    combos = _combinations(conn)
    if not any(c["id"] == combination_id for c in combos):
        raise CombinationNotFound(combination_id)
    _validate_selections(conn, values)
    _validate_name_unique(combos, values["name"],
                          exclude_id=combination_id)
    _validate_some_visible(
        combos, {combination_id: values["is_visible"]})
    assignments = ", ".join(f"{key} = %s" for key in _COMBO_COLUMNS)
    conn.execute(
        f"UPDATE asset_trend_combinations SET {assignments}"
        " WHERE id = %s",
        (*[values[key] for key in _COMBO_COLUMNS], combination_id),
    )
    conn.commit()
    return trend_view(conn)


def duplicate_combination(conn, source_id, name=None, draft=None):
    """編集中などの組み合わせを複製し、複製を編集中にする。

    name を指定したらその名前で追加し、重複は止める。draft が
    あれば下書きの内容を複製し、元の保存済みは変えない
    （Issue #880）。複製はグラフに表示する状態で作る。
    """
    _ensure_combinations(conn)
    combos = _combinations(conn)
    source = next((c for c in combos if c["id"] == source_id), None)
    if source is None:
        raise CombinationNotFound(source_id)
    if len(combos) >= MAX_COMBINATIONS:
        raise CombinationConflictError(
            f"組み合わせは最大{MAX_COMBINATIONS}つまでです。"
            "不要な組み合わせを削除してから追加してください。")
    if draft is not None:
        _validate_selections(conn, draft)
        values = {key: draft[key] for key in _COMBO_COLUMNS}
    else:
        values = {key: source[key] for key in _COMBO_COLUMNS}
    if name is None:
        taken = {c["name"] for c in combos}
        number = 1
        while f"組み合わせ{number}" in taken:
            number += 1
        name = f"組み合わせ{number}"
    _validate_name_unique(combos, name)
    values["name"] = name
    values["is_visible"] = True
    values["sort_order"] = max(c["sort_order"] for c in combos) + 1
    columns = ", ".join(values)
    marks = ", ".join(["%s"] * len(values))
    created = conn.execute(
        f"INSERT INTO asset_trend_combinations({columns})"
        f" VALUES ({marks}) RETURNING id",
        tuple(values.values()),
    ).fetchone()
    conn.commit()
    return set_editing(conn, created["id"])


def delete_combination(conn, combination_id):
    """組み合わせを削除する。最後の1つは削除できない。"""
    _ensure_combinations(conn)
    combos = _combinations(conn)
    target = next(
        (c for c in combos if c["id"] == combination_id), None)
    if target is None:
        raise CombinationNotFound(combination_id)
    if len(combos) <= 1:
        raise CombinationConflictError(
            "組み合わせは1つ以上必要です。"
            "最後の組み合わせは削除できません。")
    conn.execute(
        "DELETE FROM asset_trend_combinations WHERE id = %s",
        (combination_id,),
    )
    remaining = [c for c in combos if c["id"] != combination_id]
    if not any(c["is_visible"] for c in remaining):
        conn.execute(
            "UPDATE asset_trend_combinations SET is_visible = true"
            " WHERE id = %s",
            (remaining[0]["id"],),
        )
    conn.commit()
    row = conn.execute(
        "SELECT value FROM settings WHERE key = %s", (_EDITING_KEY,)
    ).fetchone()
    if row is not None and row["value"] == str(combination_id):
        # 削除後は隣の組み合わせへ移る（次が無ければ前、#880）。
        index = combos.index(target)
        neighbor = remaining[min(index, len(remaining) - 1)]
        return set_editing(conn, neighbor["id"])
    return trend_view(conn)


def set_editing(conn, combination_id):
    """編集する組み合わせを切り替えて保存する。"""
    _ensure_combinations(conn)
    combos = _combinations(conn)
    if not any(c["id"] == combination_id for c in combos):
        raise CombinationNotFound(combination_id)
    conn.execute(
        "INSERT INTO settings(key, value) VALUES (%s, %s)"
        " ON CONFLICT(key) DO UPDATE SET value = EXCLUDED.value",
        (_EDITING_KEY, str(combination_id)),
    )
    conn.commit()
    return trend_view(conn)
