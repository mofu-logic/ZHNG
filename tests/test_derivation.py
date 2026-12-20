"""Issue #128: 保有イベント列から保有を導出する再計算（derivation）。

仕様書 §2.3・§2.4 と ADR-006 が定める導出契約を、実装に先立って
失敗するテストで固定する。対象は新モジュール web/app/derivation.py
（まだ存在しない）:

- derive_state(events): 1つのキー（銘柄×口座区分×証券会社）の
  イベント dict の列から現在の (株数, 平均取得単価) を返す純粋関数。
  平均取得単価は shares == 0 のとき None、それ以外は Decimal で、
  計算途中では丸めない。
- rebuild_holdings(conn): event_date が NULL でないイベント
  （新モデルの記録）を持つキーについてだけ holdings 行を導出結果に
  合わせて再構築する。新モデルイベントを持たないキーには触らない。

あわせて holding_events.ratio（numeric）列の追加を固定する。

イベント dict のキー: id, kind, event_date (datetime.date),
delta_shares, price, abs_shares, abs_avg_price, ratio,
corrects_event_id, voided_at, not_in_baseline。
kind の語彙: buy / sell / baseline / baseline_correction /
correction / ratio / transfer / other_acquisition。
差分系イベントの delta_shares は符号付き（buy は正、sell は負）。

訂正（correction / baseline_correction）は項目ごとの置き換えで、
訂正側が NULL の項目は対象の元の値を使う。event_date もこの規則に
従い、訂正側の event_date が非 NULL のときだけ対象の日付を差し替える。

Red の確認: derivation モジュールが無いため純粋関数テストと
rebuild_holdings テストは ModuleNotFoundError で失敗し、スキーマ
テストは holding_events.ratio 列が無いという理由で失敗する想定。
"""
import datetime
from decimal import Decimal

import psycopg
import pytest
from psycopg.conninfo import conninfo_to_dict, make_conninfo

from conftest import (
    DB_AVAILABLE,
    TEST_DB_URL,
    run_alembic_upgrade,
    scratch_db_url,
)


D = Decimal


def jan(day):
    return datetime.date(2026, 1, day)


def ev(event_id, kind, on, **overrides):
    event = {
        "id": event_id,
        "kind": kind,
        "event_date": on,
        "delta_shares": None,
        "price": None,
        "abs_shares": None,
        "abs_avg_price": None,
        "ratio": None,
        "corrects_event_id": None,
        "voided_at": None,
        "not_in_baseline": False,
    }
    event.update(overrides)
    return event


def buy(event_id, on, shares, price, **overrides):
    return ev(event_id, "buy", on, delta_shares=shares,
              price=D(str(price)), **overrides)


def sell(event_id, on, shares, **overrides):
    """shares は売却株数（正数で渡し、delta は負にする）。"""
    return ev(event_id, "sell", on, delta_shares=-shares, **overrides)


def baseline(event_id, on, shares, avg_price, **overrides):
    return ev(event_id, "baseline", on, abs_shares=shares,
              abs_avg_price=D(str(avg_price)) if avg_price is not None else None,
              **overrides)


def derive(events):
    from app.core.derivation import derive_state

    return derive_state(events)


# ------------------------------------------------------------ 純粋関数: 基本


def test_empty_events_mean_no_holding():
    shares, avg = derive([])
    assert shares == 0
    assert avg is None


def test_buy_weighted_average():
    shares, avg = derive([buy(1, jan(5), 100, 1000),
                          buy(2, jan(6), 100, 2000)])
    assert shares == 200
    assert avg == D("1500")
    assert isinstance(avg, Decimal)


def test_buy_weighted_average_is_not_rounded():
    # 取得総額 302 を 3 株で割る。丸めると 100.67 等になるが、
    # 導出は途中で丸めないため Decimal の割り算そのものと一致する。
    shares, avg = derive([buy(1, jan(5), 1, 100),
                          buy(2, jan(6), 2, 101)])
    assert shares == 3
    assert avg == D(302) / D(3)
    assert avg != D("100.67")


def test_partial_fills_from_same_order_accumulate():
    # 約定進捗: 同じ買い注文の差分が複数回に分かれて積まれても合算される。
    shares, avg = derive([buy(1, jan(5), 30, 1000),
                          buy(2, jan(5), 30, 1000),
                          buy(3, jan(6), 40, 1000)])
    assert shares == 100
    assert avg == D("1000")


def test_partial_fills_weighted_average():
    shares, avg = derive([buy(1, jan(5), 30, 900),
                          buy(2, jan(6), 70, 1100)])
    assert shares == 100
    assert avg == D("1040")


def test_sell_keeps_average_price():
    shares, avg = derive([buy(1, jan(5), 100, 1000),
                          sell(2, jan(6), 40)])
    assert shares == 60
    assert avg == D("1000")


def test_full_sell_returns_zero_and_none_average():
    shares, avg = derive([buy(1, jan(5), 100, 1000),
                          sell(2, jan(6), 100)])
    assert shares == 0
    assert avg is None


def test_oversell_goes_negative_and_keeps_average():
    # 保有を超える sell は検証で止めず、負の株数として導出する。
    shares, avg = derive([buy(1, jan(5), 100, 1000),
                          sell(2, jan(6), 150)])
    assert shares == -50
    assert avg == D("1000")


def test_rebuy_after_full_sell_resets_average():
    shares, avg = derive([buy(1, jan(5), 100, 1000),
                          sell(2, jan(6), 100),
                          buy(3, jan(7), 50, 2000)])
    assert shares == 50
    assert avg == D("2000")


def test_other_acquisition_mixes_into_weighted_average():
    shares, avg = derive([
        buy(1, jan(5), 100, 1000),
        ev(2, "other_acquisition", jan(6), delta_shares=100,
           price=D("3000")),
    ])
    assert shares == 200
    assert avg == D("2000")


# ------------------------------------------------------------ 純粋関数: 基点


def test_baseline_replaces_earlier_deltas():
    shares, avg = derive([buy(1, jan(5), 100, 1000),
                          baseline(2, jan(10), 50, 500)])
    assert shares == 50
    assert avg == D("500")


def test_baseline_day_unmarked_deltas_and_ratio_do_not_apply():
    # 基点のある日は終了時点の状態が基点で確定する。同日の未印の
    # 差分・比率は基点に含まれているものとして適用しない。
    shares, avg = derive([
        baseline(1, jan(10), 100, 500),
        buy(2, jan(10), 100, 1500),
        ev(3, "ratio", jan(10), ratio=D("3")),
    ])
    assert shares == 100
    assert avg == D("500")


def test_same_day_multiple_baselines_last_id_wins():
    shares, avg = derive([
        baseline(1, jan(10), 100, 500),
        baseline(2, jan(10), 80, 600),
        baseline(3, jan(10), 120, 550),
    ])
    assert shares == 120
    assert avg == D("550")


def test_zero_share_baseline_means_no_holding():
    shares, avg = derive([buy(1, jan(5), 100, 1000),
                          baseline(2, jan(10), 0, None)])
    assert shares == 0
    assert avg is None


def test_deltas_after_baseline_apply_normally():
    shares, avg = derive([
        baseline(1, jan(10), 100, 500),
        buy(2, jan(11), 100, 1500),
        sell(3, jan(12), 50),
    ])
    assert shares == 150
    assert avg == D("1000")


# --------------------------------------------- 純粋関数: 基点に含まれない印


def test_not_in_baseline_buy_applies_right_after_baseline():
    # 印つきの買いは基点に吸収されず、発生日以降で最初の基点の
    # 直後に効く。
    shares, avg = derive([
        buy(1, jan(3), 100, 1500, not_in_baseline=True),
        baseline(2, jan(10), 100, 500),
    ])
    assert shares == 200
    assert avg == D("1000")


def test_unmarked_buy_before_baseline_is_absorbed():
    # 対比: 印なしの買いは基点で置き換えられる。
    shares, avg = derive([
        buy(1, jan(3), 100, 1500),
        baseline(2, jan(10), 100, 500),
    ])
    assert shares == 100
    assert avg == D("500")


def test_not_in_baseline_same_day_as_baseline_applies_after_it():
    shares, avg = derive([
        baseline(1, jan(10), 100, 500),
        buy(2, jan(10), 100, 1500, not_in_baseline=True),
    ])
    assert shares == 200
    assert avg == D("1000")


def test_not_in_baseline_absorbed_by_second_baseline():
    # 最初の基点の直後には効くが、その効きは次の基点で吸収される。
    shares, avg = derive([
        buy(1, jan(3), 100, 1500, not_in_baseline=True),
        baseline(2, jan(10), 100, 500),
        baseline(3, jan(20), 80, 600),
    ])
    assert shares == 80
    assert avg == D("600")


def test_not_in_baseline_without_later_baseline_applies_on_its_day():
    shares, avg = derive([
        buy(1, jan(3), 100, 1000, not_in_baseline=True),
        buy(2, jan(5), 100, 2000),
    ])
    assert shares == 200
    assert avg == D("1500")


# ------------------------------------------------------------ 純粋関数: 訂正


def test_baseline_correction_replaces_baseline_values():
    # abs_avg_price が NULL の項目は基点の元の値を使う。
    shares, avg = derive([
        baseline(1, jan(10), 100, 1000),
        ev(2, "baseline_correction", None, abs_shares=120,
           corrects_event_id=1),
    ])
    assert shares == 120
    assert avg == D("1000")


def test_baseline_correction_latest_id_wins():
    # 対象を指す訂正のうち最新の id だけが置き換える。最新側が
    # NULL の項目は、古い訂正ではなく対象の元の値を使う。
    shares, avg = derive([
        baseline(1, jan(10), 100, 1000),
        ev(2, "baseline_correction", None, abs_shares=120,
           abs_avg_price=D("800"), corrects_event_id=1),
        ev(3, "baseline_correction", None, abs_avg_price=D("900"),
           corrects_event_id=1),
    ])
    assert shares == 100
    assert avg == D("900")


def test_buy_correction_replaces_shares_and_price():
    shares, avg = derive([
        buy(1, jan(5), 100, 1000),
        ev(2, "correction", None, delta_shares=50, price=D("1200"),
           corrects_event_id=1),
    ])
    assert shares == 50
    assert avg == D("1200")


def test_buy_correction_partial_fields_keep_originals():
    shares, avg = derive([
        buy(1, jan(5), 100, 1000),
        ev(2, "correction", None, price=D("1200"),
           corrects_event_id=1),
    ])
    assert shares == 100
    assert avg == D("1200")


def test_date_correction_moves_buy_before_baseline_and_it_is_absorbed():
    # 訂正前: 買い（1/10）は基点（1/5）の後に効く。
    before = derive([baseline(1, jan(5), 50, 500),
                     buy(2, jan(10), 100, 1000)])
    assert before[0] == 150
    # 日付の訂正で買いが基点より前（1/3）へ移ると、基点に吸収される。
    shares, avg = derive([
        baseline(1, jan(5), 50, 500),
        buy(2, jan(10), 100, 1000),
        ev(3, "correction", jan(3), corrects_event_id=2),
    ])
    assert shares == 50
    assert avg == D("500")


def test_date_correction_moves_buy_after_baseline_and_it_applies():
    # 訂正前: 買い（1/3）は基点（1/5）に吸収される。
    before = derive([buy(1, jan(3), 100, 1000),
                     baseline(2, jan(5), 50, 500)])
    assert before[0] == 50
    # 日付の訂正で買いが基点より後（1/10）へ移ると、通常どおり効く。
    shares, avg = derive([
        buy(1, jan(3), 100, 1000),
        baseline(2, jan(5), 50, 500),
        ev(3, "correction", jan(10), corrects_event_id=1),
    ])
    assert shares == 150
    assert avg == D(125000) / D(150)


def test_voided_buy_does_not_apply():
    shares, avg = derive([
        buy(1, jan(5), 100, 1000,
            voided_at=datetime.datetime(2026, 1, 6,
                                          tzinfo=datetime.timezone.utc)),
        buy(2, jan(6), 50, 2000),
    ])
    assert shares == 50
    assert avg == D("2000")


def test_voided_correction_does_not_apply():
    shares, avg = derive([
        buy(1, jan(5), 100, 1000),
        ev(2, "correction", None, price=D("1200"),
           corrects_event_id=1,
           voided_at=datetime.datetime(2026, 1, 6,
                                         tzinfo=datetime.timezone.utc)),
    ])
    assert shares == 100
    assert avg == D("1000")


def test_correction_of_voided_target_does_not_apply():
    shares, avg = derive([
        buy(1, jan(5), 100, 1000,
            voided_at=datetime.datetime(2026, 1, 6,
                                          tzinfo=datetime.timezone.utc)),
        ev(2, "correction", None, delta_shares=50, price=D("1200"),
           corrects_event_id=1),
    ])
    assert shares == 0
    assert avg is None


# ------------------------------------------------------------ 純粋関数: 比率


def test_ratio_split_multiplies_shares_and_divides_average():
    shares, avg = derive([
        buy(1, jan(5), 100, 900),
        ev(2, "ratio", jan(6), ratio=D("3")),
    ])
    assert shares == 300
    assert avg == D("300")


def test_ratio_consolidation_floors_fractional_shares():
    # 105 株 × 0.1 = 10.5 株。端数は切り捨てて売却扱い（残りの
    # 平均単価は変わらない＝倍率で割った 10000 のまま）。
    shares, avg = derive([
        buy(1, jan(5), 105, 1000),
        ev(2, "ratio", jan(6), ratio=D("0.1")),
    ])
    assert shares == 10
    assert avg == D("10000")


def test_ratio_applies_before_same_day_deltas():
    # 比率と同日の差分は、変換後の単位で効く（比率が先）。
    shares, avg = derive([
        buy(1, jan(5), 100, 900),
        ev(2, "ratio", jan(6), ratio=D("3")),
        buy(3, jan(6), 30, 300),
    ])
    assert shares == 330
    assert avg == D("300")


# ----------------------------------------------------------- 純粋関数: 移管


def test_transfer_out_reduces_shares_and_keeps_average():
    shares, avg = derive([
        buy(1, jan(5), 100, 1000),
        ev(2, "transfer", jan(6), delta_shares=-40),
    ])
    assert shares == 60
    assert avg == D("1000")


def test_transfer_in_carries_price():
    # 移管の対: 移管先キーでは引き継いだ単価で加算される。
    shares, avg = derive([
        ev(1, "transfer", jan(6), delta_shares=40, price=D("1000")),
    ])
    assert shares == 40
    assert avg == D("1000")


def test_transfer_in_at_market_price_starts_fresh():
    # 単価付け替え: 移管先は時価で開始する。
    shares, avg = derive([
        ev(1, "transfer", jan(6), delta_shares=40, price=D("2500")),
    ])
    assert shares == 40
    assert avg == D("2500")


def test_transfer_in_mixes_into_existing_weighted_average():
    shares, avg = derive([
        buy(1, jan(5), 100, 1000),
        ev(2, "transfer", jan(6), delta_shares=100, price=D("2000")),
    ])
    assert shares == 200
    assert avg == D("1500")


# ------------------------------------------------------------ DB: スキーマ


def _apply_schema(conn):
    """スクラッチDBへ Alembic の baseline（upgrade head）を適用する。"""
    run_alembic_upgrade(scratch_db_url(conn.info.dbname))


def _conninfo(dbname):
    parts = conninfo_to_dict(TEST_DB_URL)
    parts["dbname"] = dbname
    return make_conninfo(**parts)


@pytest.fixture()
def scratch_db():
    if not DB_AVAILABLE:
        pytest.skip("test database not available (set TEST_DATABASE_URL)")
    base = conninfo_to_dict(TEST_DB_URL).get("dbname") or "stock_test"
    scratch = f"{base}_deriv_scratch"
    with psycopg.connect(_conninfo("postgres"), autocommit=True) as admin:
        admin.execute(f'DROP DATABASE IF EXISTS "{scratch}"')
        admin.execute(f'CREATE DATABASE "{scratch}"')
    conn = psycopg.connect(_conninfo(scratch))
    yield conn
    conn.close()
    with psycopg.connect(_conninfo("postgres"), autocommit=True) as admin:
        admin.execute(f'DROP DATABASE IF EXISTS "{scratch}"')


def test_schema_adds_ratio_column_to_holding_events(scratch_db):
    _apply_schema(scratch_db)
    # 冪等: 再適用しても壊れず、列は存在し続ける。
    _apply_schema(scratch_db)
    cols = {
        row[0]: row[1]
        for row in scratch_db.execute(
            "SELECT column_name, data_type FROM information_schema.columns"
            " WHERE table_schema = 'public'"
            " AND table_name = 'holding_events'"
        ).fetchall()
    }
    assert "ratio" in cols, "holding_events.ratio がありません"
    assert cols["ratio"] == "numeric"


# ------------------------------------------------------- DB: rebuild_holdings


def _insert_holding(conn, code, broker, avg_price, shares,
                    account_type="特定"):
    conn.execute(
        "INSERT INTO holdings(code, account_type, broker, avg_price,"
        " shares) VALUES (%s, %s, %s, %s, %s)",
        (code, account_type, broker, avg_price, shares),
    )


def _insert_new_event(conn, code, broker, kind, on, account_type="特定",
                      **fields):
    values = {
        "code": code,
        "account_type": account_type,
        "broker": broker,
        "kind": kind,
        "source_type": "manual",
        "source_id": None,
        "event_date": on,
        "delta_shares": None,
        "price": None,
        "abs_shares": None,
        "abs_avg_price": None,
    }
    values.update(fields)
    cols = ", ".join(values)
    marks = ", ".join(["%s"] * len(values))
    conn.execute(
        f"INSERT INTO holding_events ({cols}) VALUES ({marks})",
        tuple(values.values()),
    )


def _holdings_by_key(conn):
    rows = conn.execute(
        "SELECT code, broker, avg_price, shares FROM holdings"
    ).fetchall()
    return {(row["code"], row["broker"]): (row["shares"], row["avg_price"])
            for row in rows}


def test_rebuild_holdings_rebuilds_only_new_model_keys(db):
    from app.core.derivation import rebuild_holdings

    # キーA: 既存行があり、新モデルイベントで更新される。
    _insert_holding(db, "1111", "証券A", 999, 10)
    _insert_new_event(db, "1111", "証券A", "buy", jan(5),
                      delta_shares=100, price=1000)
    _insert_new_event(db, "1111", "証券A", "buy", jan(6),
                      delta_shares=100, price=2000)
    # キーA': 同じ銘柄でも証券会社が違えば別キー。新規に行ができる。
    _insert_new_event(db, "1111", "証券B", "baseline", jan(31),
                      abs_shares=50, abs_avg_price=800)
    # キーB: 導出で 0 株になるため既存行が削除される。
    _insert_holding(db, "2222", "証券A", 1000, 100)
    _insert_new_event(db, "2222", "証券A", "buy", jan(5),
                      delta_shares=100, price=1000)
    _insert_new_event(db, "2222", "証券A", "sell", jan(6),
                      delta_shares=-100)
    # キーC: 旧モデルのイベント（event_date が NULL）しか持たない
    # ため、既存行には触らない。
    _insert_holding(db, "3333", "証券A", 700, 70)
    _insert_new_event(db, "3333", "証券A", "buy", None,
                      delta_shares=70)
    # キーD: イベントが一切ない既存行にも触らない。
    _insert_holding(db, "4444", "証券A", 300, 30)
    db.commit()

    rebuild_holdings(db)
    db.commit()

    holdings = _holdings_by_key(db)
    assert holdings[("1111", "証券A")] == (200, D("1500"))
    assert holdings[("1111", "証券B")] == (50, D("800"))
    assert ("2222", "証券A") not in holdings
    assert holdings[("3333", "証券A")] == (70, D("700"))
    assert holdings[("4444", "証券A")] == (30, D("300"))


def test_apply_import_row_is_removed():
    """廃止された旧インポート適用ロジック（skip/overwrite/add）は
    本番コードに残っていないこと（仕様 §3.5、PR #148 レビュー）。"""
    from app import services

    assert not hasattr(services, "apply_import_row")


def _holding_row(conn, code, account_type):
    """holdings テーブルへの直接クエリで保有行を取る。

    旧 services.find_holding（#159 で削除）と同じ照合
    （code と account_type のみ、証券会社は条件に含めない）で、
    導出結果と保有行の一致の検証内容を従来と等価に保つ。
    """
    return conn.execute(
        "SELECT * FROM holdings WHERE code = %s AND account_type = %s",
        (code, account_type),
    ).fetchone()


# ------------------------------------------- DB: 現行モデルとの等価性


def test_equivalence_with_current_services(db):
    """現行 services の操作で作った保有と、等価な新モデルイベント列
    からの導出が一致すること。対象は買い・売り・手動追加・
    インポート（基点設置に一本化され、導出側では baseline で表す）
    の範囲とする。
    """
    from app import services
    from app.core.derivation import derive_state

    code = "9999"
    services.create_buy(
        db, code=code, name="テスト銘柄", avg_price=1000, shares=100,
        executed_date=jan(5), policy=None, trigger_note=None, note=None,
        status="約定済", account_type="特定", executed_shares=100)
    services.create_buy(
        db, code=code, name="テスト銘柄", avg_price=2000, shares=100,
        executed_date=jan(6), policy=None, trigger_note=None, note=None,
        status="約定済", account_type="特定", executed_shares=100)
    services.create_sale(
        db, code=code, name="テスト銘柄", buy_price=None,
        sell_price=2500, sell_shares=50, executed_shares=50,
        order_start_date=None, executed_date=jan(7), profit=None,
        status="約定済", memo=None, account_type="特定")
    # インポートは基点設置に一本化された（仕様 §3.5）: 買い・売りの
    # 積み上げ（150株・平均取得単価1500）の上に、CSVの絶対値
    # （200株・1425）を基点として置くと、その値がそのまま正になる。
    # 1425 は旧合算（add）で 50株@1200 を足した場合の加重平均と
    # 同じ値で、基点経由でも同じ最終状態に届くことを示す。
    services.apply_import_baseline(
        db, code=code, account_type="特定", broker=None,
        shares=200, avg_price=D("1425"), event_date=jan(8))
    db.commit()

    holding = _holding_row(db, code, "特定")
    assert holding is not None
    events = [
        buy(1, jan(5), 100, 1000),
        buy(2, jan(6), 100, 2000),
        sell(3, jan(7), 50),
        baseline(4, jan(8), 200, 1425),  # インポートは基点相当
    ]
    assert derive_state(events) == (holding["shares"],
                                    holding["avg_price"])

    # 手動追加（create_holding）は基点相当のイベント列と等価。
    # Issue #520: キーは指定した証券会社を持つ。
    db.execute(
        "INSERT INTO brokers(name) VALUES ('テスト証券')"
        " ON CONFLICT(name) DO NOTHING")
    services.create_holding(db, code="8888", broker="テスト証券",
                            account_type="特定",
                            avg_price=500, shares=80)
    db.commit()
    manual = _holding_row(db, "8888", "特定")
    assert manual is not None
    assert manual["broker"] == "テスト証券"
    assert derive_state([baseline(1, jan(5), 80, 500)]) == (
        manual["shares"], manual["avg_price"])


# --------------------------------- 割り切れない比率（分数）の回帰
# ratio_from／ratio_to を持つイベントは、ratio の Decimal 商では
# なく分数として正確に導出すること（レビュー要対応1）。


def test_ratio_from_to_consolidation_3_to_1_is_exact():
    # ratio には循環小数の近似（Decimal(1)/Decimal(3)）が入って
    # いても、ratio_from／ratio_to が正として 1株@2700 になる。
    shares, avg = derive([
        buy(1, jan(5), 3, 900),
        ev(2, "ratio", jan(6), ratio=D(1) / D(3),
           ratio_from=3, ratio_to=1),
    ])
    assert shares == 1
    assert avg == D("2700")


def test_ratio_from_to_consolidation_3_to_2_is_exact():
    shares, avg = derive([
        buy(1, jan(5), 3, 900),
        ev(2, "ratio", jan(6), ratio=D(2) / D(3),
           ratio_from=3, ratio_to=2),
    ])
    assert shares == 2
    assert avg == D("1350")


def test_ratio_from_to_floors_fractional_shares():
    # 5株 を 3→1: 5/3株 → 1株。平均単価は 900×3÷1 = 2700。
    shares, avg = derive([
        buy(1, jan(5), 5, 900),
        ev(2, "ratio", jan(6), ratio=D(1) / D(3),
           ratio_from=3, ratio_to=1),
    ])
    assert shares == 1
    assert avg == D("2700")


def test_ratio_correction_merges_ratio_from_and_ratio_to():
    # 訂正が ratio_from／ratio_to を差し替えれば、導出も差し替え後の
    # 分数で計算する（_MERGE_FIELDS に含まれること）。
    shares, avg = derive([
        buy(1, jan(5), 3, 900),
        ev(2, "ratio", jan(6), ratio=D("3"), ratio_from=1, ratio_to=3),
        ev(3, "correction", None, corrects_event_id=2,
           ratio_from=3, ratio_to=1),
    ])
    assert shares == 1
    assert avg == D("2700")
