"""Issue #502: PBR・自己資本比率・時価総額のJ-Quants計算反映。

仕様（Issue #502コメント 2026-12-18、ろじさん依頼）:

- 保有＋購入候補の最新日次スナップショットへ、夜間バッチ／手動更新の
  J-Quants反映（apply_jquants_updates）で、配当予想の有無にかかわらず
  PBR・自己資本比率・時価総額を反映する。新規登録時の銘柄解決
  （stock_resolve.fetch_one_quote）でも最新終値で同じ指標を保存する。
- 項目ごとに値が空でない最新の開示を使う（開示日・開示時刻・開示番号順）。
  - PBR = 最新終値 ÷ BPS。BPS無し／0以下／終値無しは空欄。
  - 自己資本比率 = EqAR。EqAR無しなら同じ開示のEqとTAが両方ある
    場合のみ Eq ÷ TA × 100。無ければ空欄。
  - 時価総額（百万円） = 最新終値 × (ShOutFY − TrShFY) ÷ 1,000,000。
    TrShFY空なら0とみなさず空欄。株式数0以下／終値無しも空欄。
- 使った開示日を項目ごとに日次スナップショットへ保持する
  （別々の日付になり得る）。
- 購入候補画面でPBR・自己資本比率の根拠開示日と
  「J-Quants・無料枠は12週間遅延」を表示。銘柄詳細画面でPBR・
  自己資本比率・時価総額と各根拠開示日・12週間遅延を表示。
  CSVは一覧表表示項目と揃える。
- 値が無い銘柄は空欄。反映対象の最新行では計算できない項目を
  NULLへ上書きし、古いYahoo値を引き継がない。
- NC系（NCBPS・NCEqAR等）は使わない。
- ROE（2026-12-18追加指示）: 財務サマリー payload のROE項目
  そのもの（計算不要）。通期（CurPerType=FY）行のみで、銘柄ごとに
  最新の非空ROEと開示日を保持・表示し、12週間遅延を明示する。
  payload の単位は比率（例 0.054=5.4%）で、保存単位は既存の
  自己資本比率（equity_ratio、%値）と揃えて%値（5.4）とする。
  表示も%とする。NCROEは使わない。値が無い銘柄は空欄で、
  古い値を引き継がない。AI相談文脈のEDINET ROE計算は変更しない。

テスト側の契約として固定する点（実装担当への申し送り）:

- 開示日列名は配当予想の dividend_disc_date に倣い、
  pbr_disc_date / equity_ratio_disc_date / market_cap_disc_date とする。
  計算できない項目の開示日はNULL（使っていない開示の日付を残さない）。
- 購入候補画面・CSVの列見出しは「PBRの開示日」「自己資本比率の開示日」。
  候補API（CandidateOut）にも pbr_disc_date / equity_ratio_disc_date
  を含める（dividend_disc_date と同じ扱い）。
- 銘柄解決の fields キーは既存の保存経路（fetch_store._store_snapshot）
  が読む「PBR（実績）」「自己資本比率（実績）」「時価総額」を使い、
  開示日は「PBR開示日」「自己資本比率開示日」「時価総額開示日」で渡す。
  候補登録では、相場表取り込み済みの最新スナップショットへ指標と
  開示日が保存され、登録応答にも反映されること。
- 「項目ごとに値が空でない最新の開示」の解釈: 自己資本比率は
  EqARがある開示、またはEqとTAが両方あって計算できる開示のうち
  最新のものを使う（Eqだけ等、計算できない新しい開示は古い値を
  塞がない）。時価総額もShOutFYとTrShFYが両方ある開示のうち
  最新のものを使う（TrShFY空の新しい開示だけでは0扱いにせず、
  計算できる開示が無ければ空欄）。一方、BPSが0以下・株式数が
  0以下など「値はあるが計算できない」開示は最新の値として扱い、
  古い開示へ遡らず空欄にする。EqAR=0は空ではない値として保持する。

前提の確認: payload項目（BPS/EqAR/Eq/TA/ShOutFY/TrShFY）は
parse_fins_payload が payload にそのまま保持し、store_rows が
jsonbへ保存する（test_payload_keeps_indicator_fields で固定）。
"""
import asyncio
import csv
import io
import re
from datetime import date

import pytest

from test_jquants_487 import _row

OLD = dict(pbr=9.9, equity_ratio=88.8, market_cap_m=777777)
NO_DIV = dict(FDivAnn="", FDivFY="", NxFDivAnn="", NxFDivFY="")
EMPTY_IND = dict(BPS="", EqAR="", Eq="", TA="", ShOutFY="", TrShFY="")
FULL_IND = dict(
    BPS="550", EqAR="42.5", Eq="42500000000", TA="100000000000",
    ShOutFY="10000000", TrShFY="1000000",
)
# close=1100 のとき: PBR=2.0 / 自己資本比率=42.5 / 時価総額=9,900百万円


def _seed_fins(db, rows):
    from app.jquants_fins import (
        ensure_jquants_schema, parse_fins_payload, store_rows)
    ensure_jquants_schema(db)
    store_rows(db, parse_fins_payload({"data": rows}))
    db.commit()


def _fin(code="9999", disc_no="202609240001", disc_date="2026-09-24",
         disc_time="15:45:00", **overrides):
    row = _row(disc_no=disc_no, code=f"{code}0", disc_date=disc_date,
               DiscTime=disc_time, **NO_DIV, **EMPTY_IND)
    row.update(overrides)
    return row


def _seed_stock(db, code="9999", *, kind="holding", close=1100,
                snap_date="2026-12-17", prev_close=1000, old=True):
    db.execute(
        "INSERT INTO stocks(code, name, market) VALUES (%s, %s, '東証')"
        " ON CONFLICT (code) DO NOTHING", (code, f"銘柄{code}"))
    if kind == "holding":
        db.execute(
            "INSERT INTO holdings(code, account_type, avg_price, shares)"
            " VALUES (%s, '特定', 800, 100)", (code,))
    elif kind == "candidate":
        db.execute("INSERT INTO candidates(code) VALUES (%s)", (code,))
    values = OLD if old else dict(
        pbr=None, equity_ratio=None, market_cap_m=None)
    db.execute(
        "INSERT INTO daily_snapshots(code, snap_date, close_price,"
        " prev_close, pbr, equity_ratio, market_cap_m)"
        " VALUES (%s, %s, %s, %s, %s, %s, %s)",
        (code, snap_date, close, prev_close, values["pbr"],
         values["equity_ratio"], values["market_cap_m"]))
    db.commit()


def _apply(db):
    from app.jquants_apply import apply_jquants_updates
    result = apply_jquants_updates(db, db)
    assert result["ng"] == 0, result
    return result


def _snap(db, code="9999", snap_date=None):
    if snap_date is None:
        return db.execute(
            "SELECT * FROM daily_snapshots WHERE code = %s"
            " ORDER BY snap_date DESC LIMIT 1", (code,)).fetchone()
    return db.execute(
        "SELECT * FROM daily_snapshots WHERE code = %s"
        " AND snap_date = %s", (code, snap_date)).fetchone()


def _assert_indicators(snap, pbr, equity, market_cap,
                       pbr_date, equity_date, market_date):
    for key, expected in (("pbr", pbr), ("equity_ratio", equity),
                          ("market_cap_m", market_cap)):
        if expected is None:
            assert snap[key] is None, (key, snap[key])
        else:
            assert float(snap[key]) == pytest.approx(expected), key
    assert snap.get("pbr_disc_date") == pbr_date
    assert snap.get("equity_ratio_disc_date") == equity_date
    assert snap.get("market_cap_disc_date") == market_date


# ------------------------------------------------------------ 前提

def test_payload_keeps_indicator_fields(db):
    """payload項目が蓄積後もそのまま読める前提を確認する。"""
    _seed_fins(db, [_fin(**FULL_IND)])
    row = db.execute(
        "SELECT payload FROM jquants_fins_summary").fetchone()
    payload = row["payload"]
    for key, expected in FULL_IND.items():
        assert payload[key] == expected, key


def test_snapshot_has_indicator_disc_date_columns(db):
    rows = db.execute(
        "SELECT column_name, data_type FROM information_schema.columns"
        " WHERE table_schema = 'public'"
        " AND table_name = 'daily_snapshots'").fetchall()
    columns = {r["column_name"]: r["data_type"] for r in rows}
    for name in ("pbr_disc_date", "equity_ratio_disc_date",
                 "market_cap_disc_date"):
        assert columns.get(name) == "date", name


# ------------------------------------------------------------ 反映の基本

def test_apply_indicators_without_dividend_forecast(db):
    """配当予想が無くても保有・候補の最新行へ指標を反映する。"""
    _seed_stock(db, "9999", kind="holding")
    _seed_stock(db, "8888", kind="candidate")
    _seed_stock(db, "7777", kind=None)  # 反映対象外
    # 最新行より古い行は触らない
    db.execute(
        "INSERT INTO daily_snapshots(code, snap_date, close_price,"
        " pbr, equity_ratio, market_cap_m)"
        " VALUES ('9999', '2026-12-16', 1000, 1.1, 11.1, 111)")
    db.commit()
    _seed_fins(db, [
        _fin("9999", **FULL_IND),
        _fin("8888", disc_no="202609240002", **FULL_IND),
        _fin("7777", disc_no="202609240003", **FULL_IND),
    ])
    _apply(db)
    disc = date(2026, 9, 24)
    _assert_indicators(_snap(db, "9999"), 2.0, 42.5, 9900,
                       disc, disc, disc)
    _assert_indicators(_snap(db, "8888"), 2.0, 42.5, 9900,
                       disc, disc, disc)
    # 対象外銘柄と古い行の既存値はそのまま
    _assert_indicators(_snap(db, "7777"), OLD["pbr"],
                       OLD["equity_ratio"], OLD["market_cap_m"],
                       None, None, None)
    old_row = _snap(db, "9999", "2026-12-16")
    assert float(old_row["pbr"]) == pytest.approx(1.1)
    assert float(old_row["market_cap_m"]) == pytest.approx(111)


def test_apply_indicators_with_dividend_forecast(db):
    """配当予想がある場合も指標と配当の両方を反映する。"""
    _seed_stock(db, "9999", kind="holding")
    _seed_fins(db, [_fin(FDivAnn="55", FEPS="110", **FULL_IND)])
    _apply(db)
    snap = _snap(db)
    disc = date(2026, 9, 24)
    _assert_indicators(snap, 2.0, 42.5, 9900, disc, disc, disc)
    assert float(snap["dividend_forecast"]) == pytest.approx(55)
    assert snap["dividend_disc_date"] == disc


def test_apply_uses_latest_disclosure_per_item(db):
    """項目ごとに別々の最新開示・開示日を使える。"""
    _seed_stock(db, "9999", kind="candidate")
    _seed_fins(db, [
        _fin(disc_no="202605010001", disc_date="2026-05-01",
             BPS="1000", EqAR="10", ShOutFY="20000000", TrShFY="0"),
        _fin(disc_no="202606010001", disc_date="2026-06-01", BPS="550"),
        _fin(disc_no="202607010001", disc_date="2026-07-01",
             EqAR="42.5"),
        _fin(disc_no="202608010001", disc_date="2026-08-01",
             ShOutFY="10000000", TrShFY="1000000"),
    ])
    _apply(db)
    _assert_indicators(
        _snap(db), 2.0, 42.5, 9900,
        date(2026, 6, 1), date(2026, 7, 1), date(2026, 8, 1))


def test_apply_ordering_by_time_then_disc_no(db):
    """同日開示は開示時刻、次に開示番号の新しい方を使う。"""
    _seed_stock(db, "9999", kind="holding")
    _seed_fins(db, [
        _fin(disc_no="202609010001", disc_date="2026-09-01",
             disc_time="15:00:00", BPS="1100", EqAR="10"),
        _fin(disc_no="202609010002", disc_date="2026-09-01",
             disc_time="16:00:00", BPS="550", EqAR="20"),
        _fin(disc_no="202609010003", disc_date="2026-09-01",
             disc_time="16:00:00", EqAR="42.5"),
    ])
    _apply(db)
    snap = _snap(db)
    assert float(snap["pbr"]) == pytest.approx(2.0)
    assert float(snap["equity_ratio"]) == pytest.approx(42.5)
    assert snap.get("pbr_disc_date") == date(2026, 9, 1)
    assert snap.get("equity_ratio_disc_date") == date(2026, 9, 1)


def test_apply_no_fins_overwrites_old_yahoo_values_with_null(db):
    """蓄積が無い銘柄は古いYahoo値を残さずNULLへ上書きする。"""
    _seed_stock(db, "9999", kind="holding")
    _seed_stock(db, "8888", kind="candidate")
    _apply(db)
    _assert_indicators(_snap(db, "9999"), None, None, None,
                       None, None, None)
    _assert_indicators(_snap(db, "8888"), None, None, None,
                       None, None, None)


def test_apply_nc_fields_are_not_used(db):
    """NC系だけの開示では全項目空欄（古い値も消す）。"""
    _seed_stock(db, "9999", kind="holding")
    _seed_fins(db, [_fin(NCBPS="550", NCEqAR="42.5",
                         NCEq="42500000000", NCTA="100000000000")])
    _apply(db)
    _assert_indicators(_snap(db), None, None, None, None, None, None)


def test_apply_without_close_price(db):
    """終値が無ければPBR・時価総額は空欄、自己資本比率は反映する。"""
    _seed_stock(db, "9999", kind="candidate", close=None)
    _seed_fins(db, [_fin(**FULL_IND)])
    _apply(db)
    _assert_indicators(_snap(db), None, 42.5, None,
                       None, date(2026, 9, 24), None)


# ------------------------------------------------------------ 項目ごとの端

def test_pbr_invalid_bps_is_blank(db):
    cases = {
        "1001": [dict(BPS="550", disc_date="2026-08-01",
                      disc_no="202608010011"),
                 dict(BPS="0")],          # 0以下は遡らず空欄
        "1002": [dict(BPS="-100")],
        "1003": [dict(NCBPS="550")],      # NC系は使わない
        "1004": [dict()],                 # BPS無し
    }
    rows = []
    for code, fins in cases.items():
        _seed_stock(db, code, kind="holding")
        for i, fin in enumerate(fins):
            fin.setdefault("disc_date", "2026-09-24")
            fin.setdefault("disc_no", f"20260924{code}{i}")
            rows.append(_fin(code, **fin))
    _apply_after_seed(db, rows)
    for code in cases:
        snap = _snap(db, code)
        assert snap["pbr"] is None, code
        assert snap.get("pbr_disc_date") is None, code


def _apply_after_seed(db, rows):
    _seed_fins(db, rows)
    _apply(db)


def test_equity_ratio_eqar_and_fallback(db):
    cases = {
        # EqARがあればEq/TAと食い違ってもEqARを正とする
        "2001": ([dict(EqAR="42.5", Eq="10000000000",
                       TA="100000000000")], 42.5, date(2026, 9, 24)),
        # EqAR無し・EqとTAが両方あれば計算で補う
        "2002": ([dict(Eq="42500000000", TA="100000000000")],
                 42.5, date(2026, 9, 24)),
        # Eqだけでは補わない
        "2003": ([dict(Eq="42500000000")], None, None),
        # TA=0では計算しない
        "2004": ([dict(Eq="42500000000", TA="0")], None, None),
        # EqAR=0は空ではない値
        "2005": ([dict(EqAR="0")], 0.0, date(2026, 9, 24)),
        # 新しいEq/TAのみの開示が古いEqARより優先される
        "2006": ([dict(EqAR="42.5", disc_date="2026-08-01",
                       disc_no="202608010021"),
                  dict(Eq="50000000000", TA="100000000000")],
                 50.0, date(2026, 9, 24)),
        # 計算できない新しい開示は古いEqARを塞がない
        "2007": ([dict(EqAR="42.5", disc_date="2026-08-01",
                       disc_no="202608010022"),
                  dict(Eq="50000000000")],
                 42.5, date(2026, 8, 1)),
        # NC系は使わない
        "2008": ([dict(NCEqAR="42.5")], None, None),
    }
    rows = []
    for code, (fins, _value, _disc) in cases.items():
        _seed_stock(db, code, kind="candidate")
        for i, fin in enumerate(fins):
            fin.setdefault("disc_date", "2026-09-24")
            fin.setdefault("disc_no", f"20260924{code}{i}")
            rows.append(_fin(code, **fin))
    _apply_after_seed(db, rows)
    for code, (_fins, value, disc) in cases.items():
        snap = _snap(db, code)
        if value is None:
            assert snap["equity_ratio"] is None, code
        else:
            assert float(snap["equity_ratio"]) == pytest.approx(value), code
        assert snap.get("equity_ratio_disc_date") == disc, code


def test_market_cap_share_counts(db):
    cases = {
        # TrShFY空は0とみなさず空欄
        "3001": ([dict(ShOutFY="10000000")], None, None),
        # TrShFY=0は値として計算する
        "3002": ([dict(ShOutFY="10000000", TrShFY="0")],
                 11000, date(2026, 9, 24)),
        # 自己株式控除後0以下は空欄
        "3003": ([dict(ShOutFY="1000000", TrShFY="1000000")],
                 None, None),
        "3004": ([dict(ShOutFY="1000000", TrShFY="2000000")],
                 None, None),
        # TrShFY空の新しい開示は計算できる古い開示を塞がない
        "3005": ([dict(ShOutFY="10000000", TrShFY="1000000",
                       disc_date="2026-08-01", disc_no="202608010031"),
                  dict(ShOutFY="20000000")],
                 9900, date(2026, 8, 1)),
        # ShOutFY無しは空欄
        "3006": ([dict(TrShFY="0")], None, None),
    }
    rows = []
    for code, (fins, _value, _disc) in cases.items():
        _seed_stock(db, code, kind="holding")
        for i, fin in enumerate(fins):
            fin.setdefault("disc_date", "2026-09-24")
            fin.setdefault("disc_no", f"20260924{code}{i}")
            rows.append(_fin(code, **fin))
    _apply_after_seed(db, rows)
    for code, (_fins, value, disc) in cases.items():
        snap = _snap(db, code)
        if value is None:
            assert snap["market_cap_m"] is None, code
        else:
            assert float(snap["market_cap_m"]) == pytest.approx(value), code
        assert snap.get("market_cap_disc_date") == disc, code


# ------------------------------------------------------------ 新規登録時の解決

MASTER_PAYLOAD = {"data": [{
    "Date": "2026-09-25", "Code": "99990", "CoName": "テスト銘柄",
    "S33Nm": "情報･通信業", "MktNm": "プライム"}]}


def _seed_master(db):
    from app.jquants_master import (
        ensure_master_schema, parse_master_payload, store_master_rows)
    ensure_master_schema(db)
    store_master_rows(db, parse_master_payload(MASTER_PAYLOAD))
    db.commit()


def _conn(db):
    class _Ctx:
        def __enter__(self):
            return db

        def __exit__(self, *exc):
            return False
    return _Ctx()


def _resolve(db, monkeypatch):
    from app import stock_resolve
    monkeypatch.setattr(stock_resolve, "_analysis_db", lambda: _conn(db))
    monkeypatch.setattr(stock_resolve, "_main_db", lambda: _conn(db))
    return asyncio.run(
        stock_resolve.fetch_one_quote("9999", allow_no_price=True))


def test_resolve_fields_include_indicators_without_dividend(db, monkeypatch):
    _seed_master(db)
    _seed_fins(db, [_fin(**FULL_IND)])
    db.execute(
        "INSERT INTO daily_snapshots(code, snap_date, close_price,"
        " prev_close) VALUES ('9999', '2026-12-17', 1100, 1000)")
    db.commit()
    _market, _name, price, fields = _resolve(db, monkeypatch)
    assert price == 1100.0
    assert fields["PBR（実績）"] == pytest.approx(2.0)
    assert fields["自己資本比率（実績）"] == pytest.approx(42.5)
    assert fields["時価総額"] == pytest.approx(9900)
    disc = date(2026, 9, 24)
    assert fields["PBR開示日"] == disc
    assert fields["自己資本比率開示日"] == disc
    assert fields["時価総額開示日"] == disc


def test_resolve_without_close_keeps_equity_only(db, monkeypatch):
    _seed_master(db)
    _seed_fins(db, [_fin(**FULL_IND)])
    _market, _name, price, fields = _resolve(db, monkeypatch)
    assert price is None
    assert fields.get("PBR（実績）") is None
    assert fields.get("時価総額") is None
    assert fields["自己資本比率（実績）"] == pytest.approx(42.5)
    assert fields["自己資本比率開示日"] == date(2026, 9, 24)


def test_store_snapshot_persists_indicator_disc_dates(db):
    from app.fetch_store import _store_snapshot
    disc = date(2026, 9, 24)
    _store_snapshot(db, "9999", 1100, {
        "PBR（実績）": 2.0, "自己資本比率（実績）": 42.5,
        "時価総額": 9900, "PBR開示日": disc,
        "自己資本比率開示日": disc, "時価総額開示日": disc,
    }, date(2026, 12, 17))
    db.commit()
    _assert_indicators(_snap(db), 2.0, 42.5, 9900, disc, disc, disc)


def test_candidate_registration_saves_indicators(client, db, monkeypatch):
    """候補登録時に最新終値で計算した指標がスナップショットへ保存される。"""
    from app import stock_resolve
    from app.routes import master as master_routes
    _seed_master(db)
    _seed_fins(db, [_fin(**FULL_IND),
                    _fin(disc_no="202609010051", disc_date="2026-09-01",
                         CurPerType="FY", ROE="0.054")])
    db.execute(
        "INSERT INTO daily_snapshots(code, snap_date, close_price,"
        " prev_close, pbr, equity_ratio, market_cap_m)"
        " VALUES ('9999', '2026-12-17', 1100, 1000, 9.9, 88.8, 777777)")
    db.commit()
    monkeypatch.setattr(stock_resolve, "_analysis_db", lambda: _conn(db))
    monkeypatch.setattr(stock_resolve, "_main_db", lambda: _conn(db))
    monkeypatch.setattr(master_routes, "fetch_one_quote",
                        stock_resolve.fetch_one_quote)
    response = client.post("/api/v1/candidates", json={"code": "9999"})
    assert response.status_code == 201, response.text
    disc = date(2026, 9, 24)
    _assert_indicators(_snap(db), 2.0, 42.5, 9900, disc, disc, disc)
    body = response.json()
    assert body["pbr"] == pytest.approx(2.0)
    assert body["equity_ratio"] == pytest.approx(42.5)
    assert body["pbr_disc_date"] == "2026-09-24"
    assert body["equity_ratio_disc_date"] == "2026-09-24"
    assert body["roe"] == pytest.approx(5.4)
    assert body["roe_disc_date"] == "2026-09-01"
    _assert_roe(_snap(db), 5.4, date(2026, 9, 1))


# ------------------------------------------------------------ 画面・CSV

def _seed_candidate_with_indicators(db):
    """項目ごとに開示日が違う候補を反映済み状態にする。"""
    _seed_stock(db, "9999", kind="candidate")
    _seed_fins(db, [
        _fin(disc_no="202606010001", disc_date="2026-06-01", BPS="550"),
        _fin(disc_no="202607010001", disc_date="2026-07-01",
             EqAR="42.5"),
        _fin(disc_no="202608010001", disc_date="2026-08-01",
             ShOutFY="10000000", TrShFY="1000000"),
    ])
    _apply(db)


def test_candidates_page_shows_indicator_disc_dates(client, db):
    _seed_candidate_with_indicators(db)
    page = client.get("/candidates")
    assert page.status_code == 200, page.text[:400]
    assert "PBRの開示日" in page.text
    assert "自己資本比率の開示日" in page.text
    assert "2026-06-01" in page.text
    assert "2026-07-01" in page.text
    assert "J-Quants" in page.text
    assert "12週間遅延" in page.text
    rows = client.get("/candidates/rows")
    assert rows.status_code == 200, rows.text[:400]
    assert "2026-06-01" in rows.text
    assert "2026-07-01" in rows.text
    listed = client.get("/api/v1/candidates").json()
    assert listed[0]["pbr_disc_date"] == "2026-06-01"
    assert listed[0]["equity_ratio_disc_date"] == "2026-07-01"


def test_candidates_csv_includes_indicator_disc_dates(client, db):
    _seed_candidate_with_indicators(db)
    response = client.get("/candidates/export.csv")
    assert response.status_code == 200, response.text[:400]
    rows = list(csv.reader(io.StringIO(
        response.content.decode("utf-8-sig"), newline="")))
    header, body = rows[0], rows[1:]
    assert "PBRの開示日" in header
    assert "自己資本比率の開示日" in header
    row = dict(zip(header, body[0]))
    assert row["PBRの開示日"] == "2026-06-01"
    assert row["自己資本比率の開示日"] == "2026-07-01"


def test_stock_detail_shows_indicators_and_disc_dates(client, db):
    _seed_candidate_with_indicators(db)
    page = client.get("/stocks/9999")
    assert page.status_code == 200, page.text[:400]
    text = re.sub(r"<[^>]+>", " ", page.text)
    assert re.search(r"PBR[^0-9]{0,40}2(?:\.0+)?\b", text), text
    assert re.search(r"自己資本比率[^0-9]{0,40}42\.50?%", text), text
    assert re.search(r"時価総額[^0-9]{0,40}9,900\s*百万円", text), text
    for disc in ("2026-06-01", "2026-07-01", "2026-08-01"):
        assert disc in text, disc
    assert "12週間遅延" in text


# ------------------------------------------------------------ ROE

def _assert_roe(snap, value, disc):
    if value is None:
        assert snap.get("roe") is None, snap.get("roe")
    else:
        assert float(snap["roe"]) == pytest.approx(value)
    assert snap.get("roe_disc_date") == disc


def test_snapshot_has_roe_columns(db):
    rows = db.execute(
        "SELECT column_name, data_type FROM information_schema.columns"
        " WHERE table_schema = 'public'"
        " AND table_name = 'daily_snapshots'").fetchall()
    columns = {r["column_name"]: r["data_type"] for r in rows}
    assert columns.get("roe") == "numeric"
    assert columns.get("roe_disc_date") == "date"


def test_apply_roe_latest_fy_disclosure(db):
    """通期行の最新非空ROEを%値で保存し、四半期行は使わない。"""
    _seed_stock(db, "9999", kind="holding")
    _seed_stock(db, "8888", kind="candidate")
    _seed_fins(db, [
        # 古い通期ROE
        _fin("9999", disc_no="202605010041", disc_date="2026-05-01",
             CurPerType="FY", ROE="0.10"),
        # 新しい四半期行にROEがあっても使わない
        _fin("9999", disc_no="202608010041", disc_date="2026-08-01",
             CurPerType="1Q", ROE="0.99"),
        # 最新の通期ROE（比率0.054 → 保存は%値5.4）
        _fin("9999", disc_no="202606010041", disc_date="2026-06-01",
             CurPerType="FY", ROE="0.054"),
        # 空の通期開示は古いROEを塞がない
        _fin("8888", disc_no="202605010042", disc_date="2026-05-01",
             CurPerType="FY", ROE="-0.032"),
        _fin("8888", disc_no="202606010042", disc_date="2026-06-01",
             CurPerType="FY", ROE=""),
    ])
    _apply(db)
    _assert_roe(_snap(db, "9999"), 5.4, date(2026, 6, 1))
    _assert_roe(_snap(db, "8888"), -3.2, date(2026, 5, 1))


def test_apply_roe_zero_and_nc_not_used(db):
    cases = {
        "4001": (dict(CurPerType="FY", ROE="0"), 0.0,
                 date(2026, 9, 24)),
        "4002": (dict(CurPerType="FY", NCROE="0.054"), None, None),
        "4003": (dict(CurPerType="2Q", ROE="0.054"), None, None),
        "4004": (dict(CurPerType="FY", ROE=""), None, None),
    }
    rows = []
    for code, (fin, _value, _disc) in cases.items():
        _seed_stock(db, code, kind="candidate")
        # 古いROE値を置き、計算できない場合はNULL上書きを確認する
        db.execute(
            "UPDATE daily_snapshots SET roe = 88.8 WHERE code = %s",
            (code,))
        db.commit()
        rows.append(_fin(code, disc_no=f"20260924{code}1", **fin))
    _apply_after_seed(db, rows)
    for code, (_fin_kw, value, disc) in cases.items():
        _assert_roe(_snap(db, code), value, disc)


def test_resolve_fields_include_roe(db, monkeypatch):
    _seed_master(db)
    _seed_fins(db, [_fin(CurPerType="FY", ROE="0.054", **FULL_IND)])
    db.execute(
        "INSERT INTO daily_snapshots(code, snap_date, close_price,"
        " prev_close) VALUES ('9999', '2026-12-17', 1100, 1000)")
    db.commit()
    _market, _name, _price, fields = _resolve(db, monkeypatch)
    assert fields["ROE（実績）"] == pytest.approx(5.4)
    assert fields["ROE開示日"] == date(2026, 9, 24)


def test_store_snapshot_persists_roe(db):
    from app.fetch_store import _store_snapshot
    disc = date(2026, 9, 24)
    _store_snapshot(db, "9999", 1100, {
        "ROE（実績）": 5.4, "ROE開示日": disc,
    }, date(2026, 12, 17))
    db.commit()
    _assert_roe(_snap(db), 5.4, disc)


def _seed_candidate_with_roe(db):
    _seed_candidate_with_indicators(db)
    _seed_fins(db, [_fin(disc_no="202609010041",
                         disc_date="2026-09-01",
                         CurPerType="FY", ROE="0.054")])
    _apply(db)


def test_candidates_page_csv_api_show_roe(client, db):
    _seed_candidate_with_roe(db)
    page = client.get("/candidates")
    assert page.status_code == 200, page.text[:400]
    assert ">ROE<" in page.text or "ROE" in page.text
    assert "ROEの開示日" in page.text
    assert "5.40%" in page.text
    assert "2026-09-01" in page.text
    rows = client.get("/candidates/rows")
    assert "5.40%" in rows.text
    assert "2026-09-01" in rows.text
    listed = client.get("/api/v1/candidates").json()
    assert listed[0]["roe"] == pytest.approx(5.4)
    assert listed[0]["roe_disc_date"] == "2026-09-01"
    response = client.get("/candidates/export.csv")
    csv_rows = list(csv.reader(io.StringIO(
        response.content.decode("utf-8-sig"), newline="")))
    header, body = csv_rows[0], csv_rows[1:]
    assert "ROE" in header
    assert "ROEの開示日" in header
    row = dict(zip(header, body[0]))
    assert row["ROE"] == "5.40%"
    assert row["ROEの開示日"] == "2026-09-01"


def test_stock_detail_shows_roe(client, db):
    _seed_candidate_with_roe(db)
    page = client.get("/stocks/9999")
    assert page.status_code == 200, page.text[:400]
    text = re.sub(r"<[^>]+>", " ", page.text)
    assert re.search(r"ROE[^0-9]{0,40}5\.40%", text), text
    assert "2026-09-01" in text
    assert "12週間遅延" in text
