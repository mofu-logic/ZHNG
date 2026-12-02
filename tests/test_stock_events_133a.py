"""Issue #133 分割PR 133a: 比率イベント（株式分割・併合）の登録・導出・削除。

仕様（133a の分割仕様）が定める契約を、実装に先立って失敗するテストで
固定する。対象はスキーマ（holding_events.event_group_id）、API
（POST /api/v1/stock-events、削除プレビュー、DELETE）、サービス層の
株式イベント一覧、取引履歴画面（GET /history）の株式イベントタブ、
保有イベント履歴ダイアログ（dashboard.html の KIND_LABEL）と
保有イベント API（GET /api/v1/holdings/{id}/events）:

1. スキーマ: holding_events に event_group_id（text）列を追加する
   （133a ではまだ使わない土台）。
2. POST /api/v1/stock-events は 201 で、kind="ratio" のみ受け付ける。
   入力は code / account_type（ACCOUNT_TYPES の許可リストのみ）/
   broker（任意。指定時は brokers マスタ登録済みの名前のみ）/
   event_date（必須）/ ratio_from・ratio_to（正の整数）/
   fraction_price（任意、0以上）。倍率 ratio_to / ratio_from を
   holding_events.ratio に記録する。検証違反は 422 で登録しない。
3. キー（銘柄×口座区分×証券会社）に新モデルイベントが無く保有行だけが
   ある場合は、開始基点（保有行の状態を前日付で置く）を先に置く。
   記録後は導出で保有が再構築される（株数は floor(株数×倍率)、
   平均取得単価は倍率で割る）。
4. 併合で端数（変換後単位で1株未満）が出る場合、端数の売却単価が
   無ければ 422。端数が出ない場合は fraction_price を記録しない。
   端数の売却単価は比率イベントの price に記録し、端数の損益は
   「端数×単価 − 端数×（変換前の平均取得単価÷倍率）」で一覧の
   戻り値から計算できる。
5. 一覧: サービス層に株式イベント一覧を返す関数があり（名前は
   実装側の裁量。本テストは *stock_event* を含む名前の関数を探索して
   振る舞いだけを固定する）、GET /history の株式イベントタブに
   「発生日／種別／銘柄／口座・証券会社／内容／操作」の表が描画される。
   比率イベントの行は種別「分割・併合」と比率（×倍率）を含み、
   端数がある場合は端数株数と損益も含む。イベントが無いときは
   従来の空状態文言「株式イベントはまだありません。」が出る。
6. 削除: POST /api/v1/stock-events/{event_id}/delete-preview は
   void を仮定した再導出の影響をキーごとに株数・平均取得単価の
   before→after で返す。DELETE /api/v1/stock-events/{event_id} は
   204 でイベントを void し影響キーを再構築する。対象が無い
   （存在しない・void 済み）場合はどちらも 404。
7. dashboard.html の KIND_LABEL に ratio='分割・併合'、
   transfer='移管・移動'、other_acquisition='その他の取得' が
   追加され、保有イベント API の応答に ratio と event_group_id が
   含まれる。（baseline の表示名は #170 で「保有状態」に変更。）

Red の確認（想定）: 現行実装には event_group_id 列、株式イベントの
API・サービス層・履歴タブの表、KIND_LABEL の3種別、保有イベント
API の ratio / event_group_id が無いため、各テストはそれらの
アサーションで失敗する想定。空状態文言のテストだけは現行でも
合格し、実装後の回帰防止として残す。
"""
import datetime
import re
from decimal import Decimal
from pathlib import Path

import psycopg
import pytest
from psycopg.conninfo import conninfo_to_dict, make_conninfo

from conftest import DB_AVAILABLE, TEST_DB_URL, seed_settings

from app import db as app_db
from app import services
from app.config import JST

TODAY = datetime.datetime.now(JST).date()
BROKER = "テスト証券"
REPO_ROOT = Path(__file__).resolve().parent.parent


def d(days_from_today):
    return TODAY + datetime.timedelta(days=days_from_today)


# ------------------------------------------------------------------ 種まき


def _seed_stock(db, code="9999"):
    db.execute(
        "INSERT INTO stocks(code, name, market)"
        " VALUES (%s, 'テスト銘柄', '東証') ON CONFLICT(code) DO NOTHING",
        (code,),
    )
    db.commit()


def _seed_broker(db, name=BROKER):
    db.execute("INSERT INTO brokers(name) VALUES (%s)", (name,))
    db.commit()


def _seed_holding(db, code="9999", account_type="特定", broker=None,
                  avg_price=900, shares=100):
    db.execute(
        "INSERT INTO holdings(code, account_type, broker, avg_price, shares)"
        " VALUES (%s, %s, %s, %s, %s)",
        (code, account_type, broker, avg_price, shares),
    )
    db.commit()


def _payload(**over):
    payload = {
        "kind": "ratio",
        "code": "9999",
        "account_type": "特定",
        "event_date": d(-5).isoformat(),
        "ratio_from": 1,
        "ratio_to": 3,
    }
    payload.update(over)
    return payload


def _post(client, **over):
    return client.post("/api/v1/stock-events", json=_payload(**over))


def _holding(db, code="9999", account_type="特定", broker=None):
    return db.execute(
        "SELECT * FROM holdings WHERE code = %s AND account_type = %s"
        " AND broker IS NOT DISTINCT FROM %s",
        (code, account_type, broker),
    ).fetchone()


def _events(db, code="9999"):
    return db.execute(
        "SELECT * FROM holding_events WHERE code = %s ORDER BY id", (code,)
    ).fetchall()


def _ratio_event(db, code="9999"):
    rows = [e for e in _events(db, code) if e["kind"] == "ratio"]
    assert rows, "比率イベントが記録されていません"
    return rows[-1]


def _assert_holding(db, shares, avg_price, **key):
    holding = _holding(db, **key)
    assert holding is not None, "保有行がありません"
    assert holding["shares"] == shares
    assert float(holding["avg_price"]) == pytest.approx(avg_price)


# ------------------------------------------------------------- スキーマ


def _schema_text():
    schema = getattr(app_db, "SCHEMA", None)
    if isinstance(schema, str):
        return schema
    raise AssertionError("db.py からスキーマ文字列を取得できませんでした")


def _conninfo(dbname):
    parts = conninfo_to_dict(TEST_DB_URL)
    parts["dbname"] = dbname
    return make_conninfo(**parts)


@pytest.fixture()
def scratch_db():
    if not DB_AVAILABLE:
        pytest.skip("test database not available (set TEST_DATABASE_URL)")
    base = conninfo_to_dict(TEST_DB_URL).get("dbname") or "stock_test"
    scratch = f"{base}_events133a_scratch"
    with psycopg.connect(_conninfo("postgres"), autocommit=True) as admin:
        admin.execute(f'DROP DATABASE IF EXISTS "{scratch}"')
        admin.execute(f'CREATE DATABASE "{scratch}"')
    conn = psycopg.connect(_conninfo(scratch))
    yield conn
    conn.close()
    with psycopg.connect(_conninfo("postgres"), autocommit=True) as admin:
        admin.execute(f'DROP DATABASE IF EXISTS "{scratch}"')


def test_schema_adds_event_group_id_column_to_holding_events(scratch_db):
    scratch_db.execute(_schema_text())
    scratch_db.commit()
    # 冪等: 再適用しても壊れず、列は存在し続ける。
    scratch_db.execute(_schema_text())
    scratch_db.commit()
    cols = {
        row[0]: row[1]
        for row in scratch_db.execute(
            "SELECT column_name, data_type FROM information_schema.columns"
            " WHERE table_schema = 'public'"
            " AND table_name = 'holding_events'"
        ).fetchall()
    }
    assert "event_group_id" in cols, (
        "holding_events.event_group_id がありません"
    )
    assert cols["event_group_id"] == "text"


# ------------------------------------------------------- 分割（比率 > 1）


def test_split_rebuilds_holding_and_records_ratio(client, db):
    _seed_stock(db)
    _seed_holding(db, avg_price=900, shares=100)
    resp = _post(client, ratio_from=1, ratio_to=3)
    assert resp.status_code == 201, resp.text
    _assert_holding(db, 300, 300)
    event = _ratio_event(db)
    assert Decimal(str(event["ratio"])) == Decimal("3")
    assert event["event_date"] == d(-5)
    assert event["account_type"] == "特定"
    assert event["voided_at"] is None


def test_split_on_new_model_key_needs_no_baseline(client, db):
    # 新モデルイベント（買い連動）を持つキーは基点を置かず変換される。
    _seed_stock(db)
    services.create_buy(
        db, code="9999", name="テスト銘柄", avg_price=900, shares=100,
        purchase_date=None, policy=None, trigger_note=None, note=None,
        status="約定済", account_type="特定",
        executed_date=d(-10), executed_shares=100,
    )
    db.commit()
    _assert_holding(db, 100, 900)
    resp = _post(client, ratio_from=1, ratio_to=3)
    assert resp.status_code == 201, resp.text
    _assert_holding(db, 300, 300)
    kinds = [e["kind"] for e in _events(db)]
    assert "baseline" not in kinds
    assert kinds.count("ratio") == 1


def test_ratio_on_holding_only_key_places_starting_baseline(client, db):
    # 保有行だけのキーは、保有行の状態を開始基点（前日付）として
    # 先に置いてから比率イベントを記録する（売買登録と同じ扱い）。
    _seed_stock(db)
    _seed_broker(db)
    _seed_holding(db, broker=BROKER, avg_price=900, shares=100)
    resp = _post(client, broker=BROKER, ratio_from=1, ratio_to=3)
    assert resp.status_code == 201, resp.text
    _assert_holding(db, 300, 300, broker=BROKER)
    baselines = [e for e in _events(db) if e["kind"] == "baseline"]
    assert len(baselines) == 1
    baseline = baselines[0]
    assert baseline["event_date"] == d(-5) - datetime.timedelta(days=1)
    assert baseline["abs_shares"] == 100
    assert float(baseline["abs_avg_price"]) == pytest.approx(900)
    assert baseline["broker"] == BROKER
    event = _ratio_event(db)
    assert event["broker"] == BROKER


# ------------------------------------------------- 併合（比率 < 1）と端数


def test_consolidation_without_fraction_needs_no_price(client, db):
    _seed_stock(db)
    _seed_holding(db, avg_price=1000, shares=100)
    resp = _post(client, ratio_from=10, ratio_to=1)
    assert resp.status_code == 201, resp.text
    _assert_holding(db, 10, 10000)
    event = _ratio_event(db)
    assert Decimal(str(event["ratio"])) == Decimal("0.1")


def test_fraction_price_is_not_recorded_when_no_fraction(client, db):
    # 端数が出ない場合は fraction_price を記録しない。
    _seed_stock(db)
    _seed_holding(db, avg_price=1000, shares=100)
    resp = _post(client, ratio_from=10, ratio_to=1, fraction_price=5000)
    assert resp.status_code == 201, resp.text
    _assert_holding(db, 10, 10000)
    event = _ratio_event(db)
    assert event["price"] is None


def test_consolidation_with_fraction_records_price_and_profit(client, db):
    # 105株@1000 を 10→1: 10.5株 → 10株@10000、端数0.5株。
    # 端数損益 = 0.5×12000 − 0.5×(1000÷0.1) = 6000 − 5000 = 1000。
    _seed_stock(db)
    _seed_holding(db, avg_price=1000, shares=105)
    resp = _post(client, ratio_from=10, ratio_to=1, fraction_price=12000)
    assert resp.status_code == 201, resp.text
    _assert_holding(db, 10, 10000)
    event = _ratio_event(db)
    assert Decimal(str(event["ratio"])) == Decimal("0.1")
    # 端数の売却単価は比率イベントの price に記録される。
    assert float(event["price"]) == pytest.approx(12000)

    rows = _list_stock_events(db)
    row = _stock_event_row(rows)
    numbers = _numbers(row)
    assert any(abs(n - 0.5) < 1e-9 for n in numbers), (
        f"一覧の戻り値に端数0.5株が現れません: {row!r}"
    )
    assert any(abs(n - 1000) < 1e-6 for n in numbers), (
        f"一覧の戻り値に端数損益1000が現れません: {row!r}"
    )


def test_consolidation_with_fraction_requires_fraction_price(client, db):
    _seed_stock(db)
    _seed_holding(db, avg_price=1000, shares=105)
    resp = _post(client, ratio_from=10, ratio_to=1)
    assert resp.status_code == 422, resp.text
    # 登録自体をしない: 比率イベントは無く、保有も変わらない。
    assert [e for e in _events(db) if e["kind"] == "ratio"] == []
    _assert_holding(db, 105, 1000)


# ---------------------------------------------------------- サービス層の一覧


def _list_stock_events(conn):
    """サービス層の株式イベント一覧関数（名前は実装側の裁量）を
    探索して呼ぶ。振る舞いだけを固定し、名前には依存しない。"""
    candidates = []
    for name in dir(services):
        if "stock_event" not in name:
            continue
        fn = getattr(services, name)
        if callable(fn):
            candidates.append((name, fn))
    assert candidates, (
        "サービス層に株式イベント一覧関数（*stock_event*）がありません"
    )
    # 一覧系（list_*）を優先し、それ以外は名前順に試す。
    candidates.sort(key=lambda nf: (0 if nf[0].startswith("list") else 1,
                                    nf[0]))
    errors = []
    for name, fn in candidates:
        try:
            rows = fn(conn)
        except TypeError as e:
            errors.append(f"{name}: {e}")
            continue
        if isinstance(rows, (list, tuple)):
            return [dict(r) if not isinstance(r, dict) else r for r in rows]
        errors.append(f"{name}: 戻り値がリストではありません")
    raise AssertionError(
        "株式イベント一覧を呼べませんでした: " + "; ".join(errors)
    )


def _stock_event_row(rows, code="9999"):
    for row in rows:
        if row.get("code") == code and row.get("kind") == "ratio":
            return row
    raise AssertionError(f"一覧に比率イベント行がありません: {rows!r}")


def _numbers(value):
    """行の値に現れる数値をすべて集める（Decimal は float 化）。"""
    found = []
    if isinstance(value, dict):
        for v in value.values():
            found.extend(_numbers(v))
    elif isinstance(value, (list, tuple)):
        for v in value:
            found.extend(_numbers(v))
    elif isinstance(value, Decimal):
        found.append(float(value))
    elif isinstance(value, (int, float)) and not isinstance(value, bool):
        found.append(float(value))
    return found


def test_service_list_returns_recorded_ratio_event(client, db):
    _seed_stock(db)
    _seed_holding(db, avg_price=900, shares=100)
    resp = _post(client, ratio_from=1, ratio_to=3)
    assert resp.status_code == 201, resp.text
    rows = _list_stock_events(db)
    row = _stock_event_row(rows)
    assert row.get("event_date") in (d(-5), d(-5).isoformat())
    assert Decimal(str(row["ratio"])) == Decimal("3")


# ------------------------------------------------------------------- 検証


@pytest.mark.parametrize(
    "over",
    [
        {"ratio_from": 0},
        {"ratio_from": -1},
        {"ratio_to": 0},
        {"ratio_to": -2},
        {"ratio_from": 1.5},
        {"fraction_price": -100},
        {"kind": "transfer"},
    ],
)
def test_create_validation_errors_are_422(client, db, over):
    _seed_stock(db)
    _seed_holding(db, avg_price=900, shares=100)
    resp = _post(client, **over)
    assert resp.status_code == 422, resp.text
    assert [e for e in _events(db) if e["kind"] == "ratio"] == []
    _assert_holding(db, 100, 900)


def test_create_rejects_account_type_outside_allowlist(client, db):
    _seed_stock(db)
    _seed_holding(db, avg_price=900, shares=100)
    resp = _post(client, account_type="一般")
    assert resp.status_code == 422, resp.text
    assert [e for e in _events(db) if e["kind"] == "ratio"] == []


def test_create_rejects_unregistered_broker(client, db):
    # 未登録の broker は既存の売買登録と同じく検証エラー（422）。
    _seed_stock(db)
    _seed_holding(db, avg_price=900, shares=100)
    resp = _post(client, broker="未登録証券")
    assert resp.status_code == 422, resp.text
    assert [e for e in _events(db) if e["kind"] == "ratio"] == []
    _assert_holding(db, 100, 900)


def test_create_requires_event_date(client, db):
    _seed_stock(db)
    _seed_holding(db, avg_price=900, shares=100)
    payload = _payload()
    del payload["event_date"]
    resp = client.post("/api/v1/stock-events", json=payload)
    assert resp.status_code == 422, resp.text


# ------------------------------------------------------------------- 削除


def _split_setup(client, db):
    _seed_stock(db)
    _seed_holding(db, avg_price=900, shares=100)
    resp = _post(client, ratio_from=1, ratio_to=3)
    assert resp.status_code == 201, resp.text
    _assert_holding(db, 300, 300)
    return _ratio_event(db)["id"]


def test_delete_preview_reports_before_after_per_key(client, db):
    event_id = _split_setup(client, db)
    resp = client.post(f"/api/v1/stock-events/{event_id}/delete-preview")
    assert resp.status_code == 200, resp.text
    numbers = _numbers(resp.json())
    # キーごとに株数 300→100、平均取得単価 300→900 が返る。
    for expected in (300, 100, 900):
        assert any(abs(n - expected) < 1e-6 for n in numbers), (
            f"プレビューに {expected} が含まれません: {resp.text}"
        )
    # プレビューは状態を変えない。
    _assert_holding(db, 300, 300)
    assert _ratio_event(db)["voided_at"] is None


def test_delete_voids_event_and_restores_holding(client, db):
    event_id = _split_setup(client, db)
    resp = client.delete(f"/api/v1/stock-events/{event_id}")
    assert resp.status_code == 204, resp.text
    _assert_holding(db, 100, 900)
    event = db.execute(
        "SELECT * FROM holding_events WHERE id = %s", (event_id,)
    ).fetchone()
    assert event["voided_at"] is not None


def test_delete_preview_unknown_id_is_404(client, db):
    resp = client.post("/api/v1/stock-events/999999/delete-preview")
    assert resp.status_code == 404, resp.text


def test_delete_unknown_id_is_404(client, db):
    resp = client.delete("/api/v1/stock-events/999999")
    assert resp.status_code == 404, resp.text


def test_delete_preview_of_voided_event_is_404(client, db):
    event_id = _split_setup(client, db)
    assert client.delete(
        f"/api/v1/stock-events/{event_id}"
    ).status_code == 204
    resp = client.post(f"/api/v1/stock-events/{event_id}/delete-preview")
    assert resp.status_code == 404, resp.text
    resp = client.delete(f"/api/v1/stock-events/{event_id}")
    assert resp.status_code == 404, resp.text


# ------------------------------------------------------- 取引履歴画面の表示


def _stock_events_panel(page):
    idx = page.index('id="panel-main-stock-events"')
    return page[idx:]


def test_history_page_renders_ratio_event_row(client, db):
    seed_settings(db)
    _seed_stock(db)
    _seed_holding(db, avg_price=900, shares=100)
    resp = _post(client, ratio_from=1, ratio_to=3)
    assert resp.status_code == 201, resp.text
    page = client.get("/history").text
    panel = _stock_events_panel(page)
    # 表の列見出し。
    for header in ("発生日", "種別", "銘柄", "内容", "操作"):
        assert header in panel, f"株式イベント表に列「{header}」がありません"
    assert "分割・併合" in panel
    assert "9999" in panel or "テスト銘柄" in panel
    assert re.search(r"×\s*3(?:\.0+)?\b", panel), (
        "比率イベントの内容に比率（×3）が含まれません"
    )
    # イベントがあるので空状態文言は出ない。
    assert "株式イベントはまだありません。" not in panel


def test_history_page_renders_fraction_in_content(client, db):
    seed_settings(db)
    _seed_stock(db)
    _seed_holding(db, avg_price=1000, shares=105)
    resp = _post(client, ratio_from=10, ratio_to=1, fraction_price=12000)
    assert resp.status_code == 201, resp.text
    page = client.get("/history").text
    panel = _stock_events_panel(page)
    assert "分割・併合" in panel
    assert "0.5" in panel, "端数0.5株が内容に含まれません"


def test_history_page_empty_state_without_events(client, db):
    # 回帰防止（現行でも合格）: イベントが無いときは従来の空状態文言。
    seed_settings(db)
    page = client.get("/history").text
    panel = _stock_events_panel(page)
    assert "株式イベントはまだありません。" in panel


# ------------------------------------------- 保有イベント履歴ダイアログとAPI


def test_dashboard_kind_label_covers_stock_event_kinds(db):
    page = (REPO_ROOT / "web/app/templates/dashboard.html").read_text(
        encoding="utf-8"
    )
    for kind, label in (
        ("ratio", "分割・併合"),
        ("transfer", "移管・移動"),
        ("other_acquisition", "その他の取得"),
    ):
        assert re.search(
            rf"{kind}\s*:\s*['\"]{re.escape(label)}['\"]", page
        ), f"KIND_LABEL に {kind}='{label}' がありません"


def test_holding_events_api_includes_ratio_and_event_group_id(client, db):
    _seed_stock(db)
    _seed_holding(db, avg_price=900, shares=100)
    db.execute(
        "INSERT INTO holding_events(code, account_type, broker, kind,"
        " source_type, source_id, event_date, ratio)"
        " VALUES ('9999', '特定', NULL, 'ratio', 'manual', NULL, %s, 3)",
        (d(-5),),
    )
    db.commit()
    holding_id = _holding(db)["id"]
    resp = client.get(f"/api/v1/holdings/{holding_id}/events")
    assert resp.status_code == 200, resp.text
    rows = [r for r in resp.json() if r["kind"] == "ratio"]
    assert rows, "保有イベントAPIに比率イベントが含まれません"
    row = rows[0]
    assert "ratio" in row, "応答に ratio が含まれません"
    assert float(row["ratio"]) == pytest.approx(3)
    assert "event_group_id" in row, "応答に event_group_id が含まれません"


# --------------------------------- 割り切れない比率（循環小数）の回帰
# 倍率を Decimal の商（28桁）で保持すると 1/3 が有限桁になり、
# 端数の無い併合でも端数が出たと誤判定され、導出で株数が 0 に
# なっていた（レビュー要対応1）。倍率は ratio_from／ratio_to の
# 分数として正確に扱うこと。


def test_schema_adds_ratio_from_and_ratio_to_columns(scratch_db):
    scratch_db.execute(_schema_text())
    scratch_db.commit()
    # 冪等: 再適用しても壊れず、列は存在し続ける。
    scratch_db.execute(_schema_text())
    scratch_db.commit()
    cols = {
        row[0]: row[1]
        for row in scratch_db.execute(
            "SELECT column_name, data_type FROM information_schema.columns"
            " WHERE table_schema = 'public'"
            " AND table_name = 'holding_events'"
        ).fetchall()
    }
    assert cols.get("ratio_from") == "integer", (
        "holding_events.ratio_from（integer）がありません"
    )
    assert cols.get("ratio_to") == "integer", (
        "holding_events.ratio_to（integer）がありません"
    )


def test_consolidation_3_to_1_without_fraction_needs_no_price(client, db):
    # 3株@900 を 3→1: ちょうど1株@2700。端数は無いので単価不要。
    _seed_stock(db)
    _seed_holding(db, avg_price=900, shares=3)
    resp = _post(client, ratio_from=3, ratio_to=1)
    assert resp.status_code == 201, resp.text
    _assert_holding(db, 1, 2700)
    event = _ratio_event(db)
    assert event["ratio_from"] == 3
    assert event["ratio_to"] == 1
    assert event["price"] is None


def test_consolidation_3_to_2_without_fraction_needs_no_price(client, db):
    # 3株@900 を 3→2: ちょうど2株@1350。端数は無いので単価不要。
    _seed_stock(db)
    _seed_holding(db, avg_price=900, shares=3)
    resp = _post(client, ratio_from=3, ratio_to=2)
    assert resp.status_code == 201, resp.text
    _assert_holding(db, 2, 1350)
    event = _ratio_event(db)
    assert event["ratio_from"] == 3
    assert event["ratio_to"] == 2


def test_consolidation_3_to_1_with_fraction_records_exact_profit(client, db):
    # 5株@900 を 3→1: 5/3株 → 1株@2700、端数2/3株。
    # 端数損益 = 2/3×3000 − 2/3×(900÷(1/3)) = 2000 − 1800 = 200。
    _seed_stock(db)
    _seed_holding(db, avg_price=900, shares=5)
    resp = _post(client, ratio_from=3, ratio_to=1)
    assert resp.status_code == 422, resp.text
    resp = _post(client, ratio_from=3, ratio_to=1, fraction_price=3000)
    assert resp.status_code == 201, resp.text
    _assert_holding(db, 1, 2700)
    rows = _list_stock_events(db)
    row = _stock_event_row(rows)
    numbers = _numbers(row)
    assert any(abs(n - 2 / 3) < 1e-9 for n in numbers), (
        f"一覧の戻り値に端数2/3株が現れません: {row!r}"
    )
    assert any(abs(n - 200) < 1e-6 for n in numbers), (
        f"一覧の戻り値に端数損益200が現れません: {row!r}"
    )


# ------------------------------------------- 同日の差分と比率の処理順


def test_ratio_before_ignores_same_day_delta(client, db):
    # 比率は同日の差分より先に適用される仕様のため、同日に買いが
    # あっても比率イベントの before は同日の差分を含まない。
    # 前日の買い100株@900、同日の買い100株@600があるキーへ同日に
    # 1->3の分割を登録すると、比率の before/after は
    # (100株, 900円) -> (300株, 300円) になる。導出後の保有は
    # 比率適用後の300株@300に同日の買い100株@600が混ざり400株@375。
    _seed_stock(db)
    services.create_buy(
        db, code="9999", name="テスト銘柄", avg_price=900, shares=100,
        purchase_date=None, policy=None, trigger_note=None, note=None,
        status="約定済", account_type="特定",
        executed_date=d(-10), executed_shares=100,
    )
    services.create_buy(
        db, code="9999", name="テスト銘柄", avg_price=600, shares=100,
        purchase_date=None, policy=None, trigger_note=None, note=None,
        status="約定済", account_type="特定",
        executed_date=d(-5), executed_shares=100,
    )
    db.commit()
    resp = _post(client, ratio_from=1, ratio_to=3)
    assert resp.status_code == 201, resp.text
    event = _ratio_event(db)
    assert event["shares_before"] == 100
    assert event["shares_after"] == 300
    assert float(event["avg_price_before"]) == pytest.approx(900)
    assert float(event["avg_price_after"]) == pytest.approx(300)
    _assert_holding(db, 400, 375)
