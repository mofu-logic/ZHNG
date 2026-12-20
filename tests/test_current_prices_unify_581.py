"""Issue #581: 銘柄解決・反映・ガードの価格入力を current_prices に統一する。

背景（仕様）:
- 他画面の現在値は current_prices（終値のある直近行の終値）だが、
  銘柄解決（stock_resolve.fetch_one_quote）の価格は最新行の終値
  のみだった。最新行の終値が NULL の日（売買なし・相場表の部分
  取り込み等）は、現在値が出ている銘柄でも解決価格が無く、
  配当利回り・PER・PBR・時価総額が計算されず、登録時保存
  （fetch_store.save_resolved_snapshot）が既存指標を空で上書き
  する。価格必須（allow_no_price=False）でも不当に失敗する。
- fields の前日終値・始値・高値・安値・出来高も最新行の終値が
  ある場合だけ入っていたため、終値が一度も無い銘柄では前日
  終値代替（候補登録）が実経路で働かず、価格妥当性ガード
  （#79）も前日終値代替に対して発火しない穴があった。既存の
  ガード／代替テストはフェイクページ由来の fields で検証して
  いたため、この穴を捉えていなかった。
- 反映経路（夜間バッチの jquants_apply.apply_jquants_updates と
  登録時保存 save_resolved_snapshot の利回り補完）も最新行の
  終値だけを価格入力にしており、最新行の終値が NULL だと
  利回り・PER・PBR・時価総額が空で上書きされる。

このテストが固定する契約（実装担当向け）:
- fetch_one_quote の価格は current_prices（終値のある直近行）。
  最新行の終値が NULL でも直近終値を返し、その価格で配当
  利回り・PER・PBR・時価総額を計算する。allow_no_price=False
  でも直近終値があれば失敗しない。
- fields の前日終値・始値・高値・安値・出来高は最新行の値で、
  最新行の終値の有無にかかわらず入れる（前日終値の正は
  銘柄詳細・AI相談文脈と同じく最新スナップショットの
  prev_close）。終値が一度も無くても前日終値が fields に入る。
- apply_jquants_updates / save_resolved_snapshot の価格入力も
  current_prices。最新行の終値が NULL でも直近終値で利回り・
  PER・PBR・時価総額を計算して最新行へ反映し、空で上書き
  しない。
- 候補登録の前日終値代替ガードは実経路（実 fetch_one_quote）で
  発火する: 終値が無く前日終値代替が異常値（出来高と同値）の
  場合は 502 で登録しない。直近終値が前日終値比 ±30% 超の
  異常値の場合も、最新行の終値が NULL でもガードで 502。
"""
import asyncio
from datetime import date

import pytest

from test_jquants_487 import _row

CODE = "9999"
# close=1100 のとき: 配当55→利回り5.0% / FEPS110→PER10 /
# BPS550→PBR2.0 / 時価総額9,900百万円（#502 指標テストと同じ種）
FULL_IND = dict(
    BPS="550", EqAR="0.425", Eq="42500000000", TA="100000000000",
    ShOutFY="10000000", TrShFY="1000000",
)


def _conn(db):
    class _Ctx:
        def __enter__(self):
            return db

        def __exit__(self, *exc):
            return False
    return _Ctx()


def _wire_real_resolve(db, monkeypatch):
    """実解決をテストDBへ向け、候補入口の差し替えも実体に戻す。"""
    from app import stock_resolve
    from app.routes import master as master_routes
    monkeypatch.setattr(stock_resolve, "_analysis_db", lambda: _conn(db))
    monkeypatch.setattr(stock_resolve, "_main_db", lambda: _conn(db))
    monkeypatch.setattr(
        master_routes, "fetch_one_quote", stock_resolve.fetch_one_quote)
    return stock_resolve


def _seed_stock(db, code=CODE):
    db.execute(
        "INSERT INTO stocks(code, name, market, industry)"
        " VALUES (%s, 'テスト銘柄', '東証', '卸売業')", (code,))
    db.commit()


def _seed_fins(db, code=CODE):
    from app.jquants_fins import (
        ensure_jquants_schema, parse_fins_payload, store_rows)
    ensure_jquants_schema(db)
    row = _row(code=code + "0", disc_date="2026-09-24", FEPS="110",
               FDivAnn="55", **FULL_IND)
    store_rows(db, parse_fins_payload({"data": [row]}))
    db.commit()


def _seed_snapshot(db, snap_date, close, prev_close=None, open_price=None,
                   day_high=None, day_low=None, volume=None, code=CODE):
    db.execute(
        "INSERT INTO daily_snapshots(code, snap_date, close_price,"
        " prev_close, open_price, day_high, day_low, volume)"
        " VALUES (%s, %s, %s, %s, %s, %s, %s, %s)",
        (code, snap_date, close, prev_close, open_price, day_high,
         day_low, volume))
    db.commit()


def _seed_latest_null_with_earlier_close(db):
    """直近終値 1100（12-17）あり、最新行（12-18）の終値は NULL。"""
    _seed_snapshot(db, "2026-12-17", 1100, prev_close=1000)
    _seed_snapshot(db, "2026-12-18", None, prev_close=1050,
                   open_price=1060, day_high=1080, day_low=1040,
                   volume=12345)


def _latest(db, code=CODE):
    return db.execute(
        "SELECT * FROM daily_snapshots WHERE code = %s"
        " ORDER BY snap_date DESC LIMIT 1", (code,)).fetchone()


# ------------------------------------------------------------ 銘柄解決

def test_resolve_uses_current_prices_when_latest_close_null(
        db, monkeypatch):
    _seed_stock(db)
    _seed_fins(db)
    _seed_latest_null_with_earlier_close(db)
    stock_resolve = _wire_real_resolve(db, monkeypatch)
    _market, _name, price, fields = asyncio.run(
        stock_resolve.fetch_one_quote(CODE, allow_no_price=True))
    # 価格は current_prices（終値のある直近行）の 1100
    assert price == 1100.0
    # 前日終値・四本値・出来高は最新行の値（終値 NULL でも入る）
    assert fields["前日終値"] == 1050.0
    assert fields["始値"] == 1060.0
    assert fields["高値"] == 1080.0
    assert fields["安値"] == 1040.0
    assert fields["出来高"] == 12345.0
    # 価格依存の配当・指標も直近終値で計算される
    assert fields["配当利回り（会社予想）"] == pytest.approx(5.0)
    assert fields["PER（会社予想）"] == pytest.approx(10.0)
    assert fields["PBR（実績）"] == pytest.approx(2.0)
    assert fields["時価総額"] == pytest.approx(9900)


def test_resolve_price_required_succeeds_with_current_prices(
        db, monkeypatch):
    # allow_no_price=False でも、直近終値があれば価格必須を満たす
    _seed_stock(db)
    _seed_latest_null_with_earlier_close(db)
    stock_resolve = _wire_real_resolve(db, monkeypatch)
    _market, _name, price, _fields = asyncio.run(
        stock_resolve.fetch_one_quote(CODE))
    assert price == 1100.0


def test_resolve_no_close_ever_still_puts_prev_close_in_fields(
        db, monkeypatch):
    # 終値が一度も無くても、前日終値代替・ガードの入力になる
    # 前日終値・四本値・出来高は fields に入る
    _seed_stock(db)
    _seed_snapshot(db, "2026-12-18", None, prev_close=500,
                   open_price=510, day_high=520, day_low=490,
                   volume=777)
    stock_resolve = _wire_real_resolve(db, monkeypatch)
    _market, _name, price, fields = asyncio.run(
        stock_resolve.fetch_one_quote(CODE, allow_no_price=True))
    assert price is None
    assert fields["前日終値"] == 500.0
    assert fields["始値"] == 510.0
    assert fields["高値"] == 520.0
    assert fields["安値"] == 490.0
    assert fields["出来高"] == 777.0


# ---------------------------------------------------------------- 反映

def test_apply_uses_current_prices_when_latest_close_null(db):
    """夜間反映: 最新行の終値 NULL でも直近終値で指標を計算する。"""
    from app.jquants_apply import apply_jquants_updates
    _seed_stock(db)
    _seed_fins(db)
    _seed_latest_null_with_earlier_close(db)
    result = apply_jquants_updates(db, db, run_id=1)
    assert result["ok"] == 1
    snap = _latest(db)
    assert snap["snap_date"] == date(2026, 12, 18)
    assert float(snap["dividend_forecast"]) == 55.0
    # 空で上書きせず、直近終値 1100 で計算した値が入る
    assert float(snap["dividend_yield"]) == pytest.approx(5.0)
    assert float(snap["per"]) == pytest.approx(10.0)
    assert float(snap["pbr"]) == pytest.approx(2.0)
    assert float(snap["market_cap_m"]) == pytest.approx(9900)


def test_save_resolved_snapshot_yield_uses_current_prices(db):
    """登録時保存の利回り補完も current_prices を価格入力にする。"""
    from app.fetch_store import save_resolved_snapshot
    _seed_stock(db)
    _seed_latest_null_with_earlier_close(db)
    save_resolved_snapshot(db, CODE, {
        "1株配当（会社予想）": 55.0,
        "配当予想開示日": date(2026, 9, 24),
    })
    db.commit()
    snap = _latest(db)
    assert snap["snap_date"] == date(2026, 12, 18)
    assert float(snap["dividend_yield"]) == pytest.approx(5.0)


def test_candidate_registration_saves_indicators_from_current_prices(
        client, db, monkeypatch):
    """候補登録（実解決）で既存指標を空で上書きしない。"""
    _seed_stock(db)
    _seed_fins(db)
    _seed_latest_null_with_earlier_close(db)
    db.execute(
        "UPDATE daily_snapshots SET pbr = 9.9, market_cap_m = 777777"
        " WHERE code = %s AND snap_date = '2026-12-18'", (CODE,))
    db.commit()
    _wire_real_resolve(db, monkeypatch)
    response = client.post("/api/v1/candidates", json={"code": CODE})
    assert response.status_code == 201, response.text
    assert response.json()["close_price"] == 1100.0
    assert response.json()["price_is_prev_close"] is False
    snap = _latest(db)
    assert float(snap["dividend_yield"]) == pytest.approx(5.0)
    assert float(snap["per"]) == pytest.approx(10.0)
    assert float(snap["pbr"]) == pytest.approx(2.0)
    assert float(snap["market_cap_m"]) == pytest.approx(9900)


# ------------------------------------------ 候補登録の前日終値代替ガード

def test_candidate_guard_rejects_implausible_prev_close_substitute(
        client, db, monkeypatch):
    """実経路: 終値なし・前日終値代替が出来高と同値なら 502。

    フェイク fields では検証済みだったが、実解決が前日終値・
    出来高を fields に入れていなかったため実経路では発火して
    いなかった穴を固定する。
    """
    _seed_stock(db)
    _seed_snapshot(db, "2026-12-18", None, prev_close=500,
                   open_price=510, day_high=520, day_low=490,
                   volume=500)
    _wire_real_resolve(db, monkeypatch)
    response = client.post("/api/v1/candidates", json={"code": CODE})
    assert response.status_code == 502, response.text
    assert "implausible quote rejected" in response.json()["detail"]
    assert db.execute(
        "SELECT count(*) AS c FROM candidates").fetchone()["c"] == 0


def test_candidate_guard_rejects_current_price_move_over_30pct(
        client, db, monkeypatch):
    """実経路: 直近終値が前日終値比 +40% の異常値なら 502。

    最新行の終値が NULL でも、価格（current_prices）と前日終値
    の両方がガードへ渡ることを固定する。
    """
    _seed_stock(db)
    _seed_snapshot(db, "2026-12-17", 1400, prev_close=1000)
    _seed_snapshot(db, "2026-12-18", None, prev_close=1000,
                   open_price=1380, day_high=1450, day_low=1350,
                   volume=9999)
    _wire_real_resolve(db, monkeypatch)
    response = client.post("/api/v1/candidates", json={"code": CODE})
    assert response.status_code == 502, response.text
    assert "implausible quote rejected" in response.json()["detail"]
    assert db.execute(
        "SELECT count(*) AS c FROM candidates").fetchone()["c"] == 0
