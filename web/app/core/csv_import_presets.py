"""CSVインポートのカラム設定の名前付き保存（Issue #914）。

株式（holdings）と投資信託（investment_trusts）で保存先を分け、
同じ名前は種類が違えば使える。保存するのはカラム対応＋ヘッダ行の
有無＋証券会社だけで、CSVファイル自体や株式の時点選択は保存
しない。証券会社名の変更には追随し（core/brokers.rename_broker）、
削除済み・未登録の証券会社を指す設定も残して、選択時に画面側で
選び直しを促す（削除を止める参照にはしない）。
"""
import json

KINDS = ("holdings", "investment_trusts")

# 対応付けできる項目と利用者向けの呼び名（フォームの並び順）。
FIELDS = {
    "holdings": (
        ("code", "銘柄コード"), ("account_type", "口座"),
        ("avg_price", "平均取得単価"), ("shares", "株数"),
    ),
    "investment_trusts": (
        ("fund_name", "ファンド名"), ("account_type", "口座区分"),
        ("units", "保有口数"), ("base_price_yen", "基準価額"),
        ("avg_acquisition_amount_yen", "平均取得額"),
    ),
}
_REQUIRED = {"holdings": "code", "investment_trusts": "fund_name"}


class PresetNotFound(Exception):
    """指定したカラム設定が無い。"""


class PresetDuplicateError(Exception):
    """同じ種類に同じ名前の設定が既にある。"""


class PresetValidationError(Exception):
    """種類・項目・名前などが不正。"""


def field_labels(kind):
    return dict(FIELDS[kind])


def validate(kind, name, mapping, broker):
    """保存前の検証。整えた (name, mapping, broker) を返す。"""
    if kind not in KINDS:
        raise PresetValidationError(
            "種類（kind）は holdings / investment_trusts の"
            "いずれかを指定してください")
    name = (name or "").strip()
    if not name:
        raise PresetValidationError("設定の名前を指定してください")
    if len(name) > 100:
        raise PresetValidationError(
            "設定の名前は100文字までです")
    broker = (broker or "").strip()
    if not broker:
        raise PresetValidationError("証券会社を指定してください")
    allowed = field_labels(kind)
    cleaned = {}
    for field, spec in (mapping or {}).items():
        if field not in allowed:
            raise PresetValidationError(
                f"対応付けできない項目です: {field}")
        spec = str(spec or "").strip()
        if spec:
            cleaned[field] = spec
    required = _REQUIRED[kind]
    if required not in cleaned:
        raise PresetValidationError(
            f"{allowed[required]}の列の対応付けが必要です")
    # フォームの並び順にそろえて保存する（要約表示の順序）。
    ordered = {f: cleaned[f] for f, _ in FIELDS[kind] if f in cleaned}
    return name, ordered, broker


def _out(row):
    return {
        "id": row["id"], "kind": row["kind"], "name": row["name"],
        "mapping": row["mapping"], "has_header": row["has_header"],
        "broker": row["broker"],
    }


def list_presets(conn, kind):
    if kind not in KINDS:
        raise PresetValidationError(
            "種類（kind）は holdings / investment_trusts の"
            "いずれかを指定してください")
    rows = conn.execute(
        "SELECT * FROM csv_import_presets WHERE kind = %s"
        " ORDER BY name, id", (kind,)).fetchall()
    return [_out(r) for r in rows]


def _check_duplicate(conn, kind, name, exclude_id=None):
    row = conn.execute(
        "SELECT id FROM csv_import_presets"
        " WHERE kind = %s AND name = %s", (kind, name)).fetchone()
    if row is not None and row["id"] != exclude_id:
        raise PresetDuplicateError(
            f"「{name}」という名前の設定が既にあります。"
            "別の名前を指定してください")


def create_preset(conn, *, kind, name, mapping, has_header, broker):
    name, mapping, broker = validate(kind, name, mapping, broker)
    _check_duplicate(conn, kind, name)
    row = conn.execute(
        "INSERT INTO csv_import_presets"
        "(kind, name, mapping, has_header, broker)"
        " VALUES (%s, %s, %s::jsonb, %s, %s) RETURNING *",
        (kind, name, json.dumps(mapping, ensure_ascii=False),
         bool(has_header), broker)).fetchone()
    conn.commit()
    return _out(row)


def get_preset(conn, preset_id):
    row = conn.execute(
        "SELECT * FROM csv_import_presets WHERE id = %s",
        (preset_id,)).fetchone()
    if row is None:
        raise PresetNotFound(preset_id)
    return _out(row)


def update_preset(conn, preset_id, *, mapping, has_header, broker):
    """上書き保存（名前と種類は変えない）。"""
    current = get_preset(conn, preset_id)
    _, mapping, broker = validate(
        current["kind"], current["name"], mapping, broker)
    row = conn.execute(
        "UPDATE csv_import_presets SET mapping = %s::jsonb,"
        " has_header = %s, broker = %s, updated_at = now()"
        " WHERE id = %s RETURNING *",
        (json.dumps(mapping, ensure_ascii=False),
         bool(has_header), broker, preset_id)).fetchone()
    conn.commit()
    return _out(row)


def rename_preset(conn, preset_id, name):
    current = get_preset(conn, preset_id)
    name, _, _ = validate(current["kind"], name,
                          current["mapping"], current["broker"])
    _check_duplicate(conn, current["kind"], name,
                     exclude_id=preset_id)
    row = conn.execute(
        "UPDATE csv_import_presets SET name = %s, updated_at = now()"
        " WHERE id = %s RETURNING *", (name, preset_id)).fetchone()
    conn.commit()
    return _out(row)


def delete_preset(conn, preset_id):
    row = conn.execute(
        "DELETE FROM csv_import_presets WHERE id = %s RETURNING *",
        (preset_id,)).fetchone()
    if row is None:
        conn.rollback()
        raise PresetNotFound(preset_id)
    conn.commit()
    return _out(row)


def check_name_available(conn, kind, name):
    """自動保存の名前が使えるか、インポート前に確かめる。

    取り込んだ後で重複に気づく形にしないため、名前を入れた
    インポートでは実行前に呼ぶ。使えれば整えた名前を返す。
    """
    name = (name or "").strip()
    if len(name) > 100:
        raise PresetValidationError("設定の名前は100文字までです")
    _check_duplicate(conn, kind, name)
    return name
