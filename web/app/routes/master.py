"""マスタ系ルート（/api/v1 の dividend-benefits / benefit-memos /
settings / candidates / brokers）。

main.py から分割した配当・優待マスタ、優待メモ、設定、購入候補、
証券会社のハンドラと、その専用ヘルパーを APIRouter として
ここに置く（#78 単位2b-2）。main.py 側の基盤系には依存しない。
候補の株価取得は app.yahoo.fetch_one_quote を直接 import する
（trades.py と同じ形）。
"""
import asyncio
import re

from fastapi import APIRouter, HTTPException

from app import fetch_service
from app.db import db
from app.observability import configure_otlp, emit_event
from app.routes.serializers import (
    _benefit_memo_out,
    _benefit_out,
    _candidate_out,
    _stock_judgment_out,
)
from app.schemas import (
    BenefitCreateIn,
    BenefitIn,
    BenefitMemoIn,
    BenefitMemoOut,
    BenefitOut,
    BrokerIn,
    BrokerOut,
    CandidateIn,
    CandidateOut,
    CandidatePreviewOut,
    CandidateUpdateIn,
    SettingsIn,
    SettingsOut,
    StockResolveOut,
    StockJudgmentIn,
    StockJudgmentOut,
)
from app.services import (
    apply_benefit_status_change,
    broker_exists,
    current_benefit_status,
    broker_reference_counts,
    broker_reference_summary,
    candidate_exists,
    create_broker,
    delete_benefit,
    delete_broker,
    delete_candidate,
    get_benefit_memo_row,
    get_stock_judgment,
    list_benefit_memo_rows,
    list_brokers,
    list_candidate_rows,
    register_candidate,
    rename_broker,
    update_benefit,
    update_candidate,
    upsert_benefit_memo,
    upsert_stock_judgment,
    upsert_stock_info,
    validate_benefit_status_transition,
)
from app.settings import (
    prune_app_logs,
    settings_full_view,
    settings_log_values,
    update_settings,
)
from app.yahoo import fetch_one_quote

router = APIRouter()

# 配当・優待マスタ1行の取得（#114: 優待項目は benefits 側が正）。
_MASTER_ROW_SELECT = (
    "SELECT d.code, d.dividend_forecast, d.dividend_auto,"
    " d.created_on, s.name, b.benefit_value, b.benefit_desc,"
    " b.benefit_status"
    " FROM dividend_benefits d"
    " LEFT JOIN stocks s ON s.code = d.code"
    " LEFT JOIN benefits b ON b.code = d.code"
)


@router.get("/api/v1/dividend-benefits", response_model=list[BenefitOut], tags=["dividend-benefits"])
def api_benefits_list():
    with db() as conn:
        rows = conn.execute(
            _MASTER_ROW_SELECT + " ORDER BY d.code"
        ).fetchall()
    return [_benefit_out(r) for r in rows]


@router.get("/api/v1/dividend-benefits/{code}", response_model=BenefitOut, tags=["dividend-benefits"])
def api_benefits_get(code: str):
    with db() as conn:
        row = conn.execute(
            _MASTER_ROW_SELECT + " WHERE d.code = %s",
            (code,),
        ).fetchone()
    if row is None:
        raise HTTPException(status_code=404, detail="dividend benefit not found")
    return _benefit_out(row)


@router.post("/api/v1/dividend-benefits", status_code=201, response_model=BenefitOut, tags=["dividend-benefits"])
def api_benefits_create(payload: BenefitCreateIn):
    code = payload.code.strip().upper()
    if payload.benefit_status is not None:
        # 起点は固定値ではなく、その銘柄の現在の状態（既存銘柄への
        # 追加でも禁止遷移を通さず、許可遷移を誤って拒否しない）。
        with db() as conn:
            current = current_benefit_status(conn, code)
        try:
            validate_benefit_status_transition(
                current, payload.benefit_status)
        except ValueError as e:
            raise HTTPException(status_code=422, detail=str(e))
    # 銘柄名は既存の名称解決と同じく Yahoo 取得で引く。取得できない
    # コードではマスタ行も benefits 行も作らない（候補登録と同じ）。
    try:
        market, name, price, fields = asyncio.run(
            fetch_one_quote(code, allow_no_price=True))
    except RuntimeError as e:
        raise HTTPException(
            status_code=502, detail=f"銘柄情報を取得できませんでした: {e}"
        )
    if not name:
        name = code
    with db() as conn:
        upsert_stock_info(conn, code, name, market)
        conn.execute(
            "INSERT INTO dividend_benefits(code) VALUES (%s)"
            " ON CONFLICT(code) DO NOTHING",
            (code,),
        )
        apply_benefit_status_change(conn, code, payload.benefit_status)
        conn.commit()
        row = conn.execute(
            _MASTER_ROW_SELECT + " WHERE d.code = %s",
            (code,),
        ).fetchone()
    emit_event("master.added", code=code, name=name)
    return _benefit_out(row)


@router.put("/api/v1/dividend-benefits/{code}", response_model=BenefitOut, tags=["dividend-benefits"])
def api_benefits_update(code: str, payload: BenefitIn):
    with db() as conn:
        try:
            updated = update_benefit(conn, code, **payload.model_dump(exclude_unset=True))
        except ValueError as e:
            raise HTTPException(status_code=422, detail=str(e))
        if not updated:
            raise HTTPException(
                status_code=404, detail="dividend benefit not found"
            )
        conn.commit()
        row = conn.execute(
            _MASTER_ROW_SELECT + " WHERE d.code = %s",
            (code,),
        ).fetchone()
    emit_event("master.updated", code=code)
    return _benefit_out(row)


@router.delete("/api/v1/dividend-benefits/{code}", status_code=204, tags=["dividend-benefits"])
def api_benefits_delete(code: str):
    code = code.strip().upper()
    with db() as conn:
        exists = conn.execute(
            "SELECT 1 FROM dividend_benefits WHERE code = %s", (code,)
        ).fetchone()
        if exists is None:
            raise HTTPException(
                status_code=404, detail="dividend benefit not found")
        held = conn.execute(
            "SELECT 1 FROM holdings WHERE code = %s LIMIT 1", (code,)
        ).fetchone()
        if held is not None:
            raise HTTPException(
                status_code=409,
                detail="保有している銘柄は配当・優待マスタから削除できません",
            )
        delete_benefit(conn, code)
        conn.commit()
    emit_event("master.deleted", code=code)
    return None


@router.put("/api/v1/stock-judgments/{code}", response_model=StockJudgmentOut, tags=["stock-judgments"])
def api_stock_judgments_update(code: str, payload: StockJudgmentIn):
    code = code.strip().upper()
    with db() as conn:
        updated = upsert_stock_judgment(
            conn, code, **payload.model_dump(exclude_unset=True)
        )
        if not updated:
            raise HTTPException(
                status_code=404, detail="銘柄が見つかりませんでした"
            )
        conn.commit()
        row = get_stock_judgment(conn, code)
    emit_event("stock_judgment.updated", code=code)
    return _stock_judgment_out(row)


@router.get("/api/v1/benefit-memos", response_model=list[BenefitMemoOut], tags=["benefit-memos"])
def api_benefit_memos_list():
    with db() as conn:
        rows = list_benefit_memo_rows(conn)
    return [_benefit_memo_out(r) for r in rows]


@router.put("/api/v1/benefit-memos/{code}", response_model=BenefitMemoOut, tags=["benefit-memos"])
def api_benefit_memos_update(code: str, payload: BenefitMemoIn):
    code = code.strip().upper()
    with db() as conn:
        updated = upsert_benefit_memo(
            conn, code, **payload.model_dump(exclude_unset=True)
        )
        if not updated:
            raise HTTPException(
                status_code=404, detail="銘柄が見つかりませんでした"
            )
        conn.commit()
        row = get_benefit_memo_row(conn, code)
    emit_event("benefit_memo.updated", code=code)
    return _benefit_memo_out(row)


@router.get("/api/v1/settings", response_model=SettingsOut, tags=["settings"])
def api_settings_get():
    with db() as conn:
        view = settings_full_view(conn)
    return view


@router.put("/api/v1/settings", response_model=SettingsOut, tags=["settings"])
def api_settings_update(payload: SettingsIn):
    with db() as conn:
        # While a fetch is in progress (running, or waiting for a
        # scheduled retry), the start time must not move (Issue #236).
        # The settings form always sends every field, so only a value
        # that differs from the stored one is a change; reject the
        # whole update then, and let same-value saves through.
        if (
            fetch_service.fetch_in_progress()
            and payload.fetch_start_time
            != settings_full_view(conn)["fetch_start_time"]
        ):
            raise HTTPException(
                status_code=409,
                detail=(
                    "データ取得中のため開始時刻を変更できませんでした"
                ),
            )
        before = settings_log_values(conn)
        values = update_settings(conn, **payload.model_dump())
        # A shorter retention applies immediately, not at next startup.
        prune_app_logs(conn, payload.log_retention_days)
        conn.commit()
        view = settings_full_view(conn)
    # 変更前後の値を残す（docs/screens/logs.md「記録の対象」）。
    # 従来のキー（変更後の値）は互換のためそのまま残し、
    # *_before / *_after を足す。秘密・接続先は含めない。
    emit_event(
        "settings.updated", **values,
        **{f"{key}_before": before.get(key) for key in values},
        **{f"{key}_after": values[key] for key in values},
    )
    # Toggling the OTel integration takes effect without a restart.
    configure_otlp(payload.otel_enabled, payload.otel_endpoint)
    return view


@router.put("/api/v1/candidates/{code}", response_model=CandidateOut, tags=["candidates"])
def api_candidates_update(code: str, payload: CandidateUpdateIn):
    code = code.strip().upper()
    with db() as conn:
        updated = update_candidate(
            conn, code, **payload.model_dump(exclude_unset=True)
        )
        conn.commit()
        if not updated:
            raise HTTPException(
                status_code=404, detail="購入候補に登録されていません"
            )
        row = [r for r in list_candidate_rows(conn) if r["code"] == code][0]
    emit_event("candidate.updated", code=code)
    return _candidate_out(row)


@router.get("/api/v1/candidates", response_model=list[CandidateOut], tags=["candidates"])
def api_candidates_list():
    with db() as conn:
        rows = list_candidate_rows(conn)
    return [_candidate_out(r) for r in rows]


def _price_or_prev_close(price, fields):
    """The price a candidate is shown / registered with.

    A live price wins as-is. When Yahoo shows no current price,
    the previous close stands in for it and the caller flags the
    substitution so the UI can say so. With neither, there is no
    price to show at all: a 422, shared by preview and create so
    the wording cannot drift between them."""
    if price is not None:
        return price, False
    prev_close = fields.get("前日終値")
    if prev_close is None or prev_close <= 0:
        raise HTTPException(
            status_code=422,
            detail="株価が表示されていません。時間をおいて再度お試しください。",
        )
    return prev_close, True


def _guard_candidate_price(price, fields):
    """候補経路の保存前ガード（#79）：解決後の実効価格（前日終値
    代替を含む）に対して価格妥当性の条件だけを適用する。始値・
    高値・安値・出来高は候補経路では保存・使用しないため、その
    全欠落の条件は適用しない（J1）。ガードは候補経路側に置き、
    fetch_one_quote には入れない（J2）。"""
    rejection = fetch_service._price_plausibility_rejection(price, fields)
    if rejection is not None:
        raise RuntimeError(f"implausible quote rejected: {rejection}")



@router.get("/api/v1/stocks/resolve/{code}", response_model=StockResolveOut, tags=["stocks"])
def api_stocks_resolve(code: str):
    """名前解決専用の軽い解決（追加フォーム用）。

    マスタ（stocks）にあればそれを返し、無ければ取得して名前だけを
    返す。候補プレビューのような価格の要求はしない。解決だけでは
    マスタへ登録しない（登録は POST /api/v1/holdings の仕事）。
    """
    code = code.strip().upper()
    if not re.fullmatch(r"[0-9A-Za-z]{4,5}", code):
        raise HTTPException(
            status_code=422, detail="銘柄コードの形式が正しくありません"
        )
    with db() as conn:
        row = conn.execute(
            "SELECT name FROM stocks WHERE code = %s", (code,)
        ).fetchone()
    if row is not None and row["name"]:
        return dict(code=code, name=row["name"])
    try:
        _market, name, _price, _fields = asyncio.run(
            fetch_one_quote(code, allow_no_price=True))
    except RuntimeError:
        raise HTTPException(
            status_code=404, detail="銘柄が見つかりませんでした")
    if not name:
        raise HTTPException(
            status_code=404, detail="銘柄が見つかりませんでした")
    return dict(code=code, name=name)


@router.get("/api/v1/candidates/preview/{code}", response_model=CandidatePreviewOut, tags=["candidates"])
def api_candidates_preview(code: str):
    """Fetch a quote without registering it (the UI shows the stock
    name next to the register button so a mistyped code is caught
    before registration)."""
    code = code.strip().upper()
    if not re.fullmatch(r"[0-9A-Za-z]{4,5}", code):
        raise HTTPException(
            status_code=422, detail="銘柄コードの形式が正しくありません"
        )
    try:
        market, name, price, fields = asyncio.run(fetch_one_quote(code, allow_no_price=True))
        price, price_is_prev_close = _price_or_prev_close(price, fields)
        _guard_candidate_price(price, fields)
    except RuntimeError:
        raise HTTPException(status_code=404, detail="銘柄が見つかりませんでした")
    return dict(code=code, name=name, close_price=price,
                price_is_prev_close=price_is_prev_close)


@router.post("/api/v1/candidates", status_code=201, response_model=CandidateOut, tags=["candidates"])
def api_candidates_create(payload: CandidateIn):
    code = payload.code.strip().upper()
    with db() as conn:
        if candidate_exists(conn, code):
            raise HTTPException(
                status_code=409,
                detail="この銘柄はすでに購入候補に登録されています",
            )
    # Registration fetches the quote right away; a code that cannot be
    # fetched at all is not registered.
    try:
        market, name, price, fields = asyncio.run(fetch_one_quote(code, allow_no_price=True))
        price, price_is_prev_close = _price_or_prev_close(price, fields)
        _guard_candidate_price(price, fields)
    except RuntimeError as e:
        raise HTTPException(
            status_code=502, detail=f"銘柄情報を取得できませんでした: {e}"
        )
    if not name:
        name = code  # title parse missed; stocks.name is NOT NULL
    with db() as conn:
        register_candidate(conn, code, market, name)
        # Candidate registration keeps only the price point: no daily
        # snapshot is written for a research stock (Issue #137).
        fetch_service._store_quote(
            conn, code, price, fields, None,
            update_dividend=False, store_snapshot=False,
        )
        conn.commit()
        row = [r for r in list_candidate_rows(conn) if r["code"] == code][0]
    emit_event("candidate.added", code=code, name=name)
    out = _candidate_out(row)
    out["close_price"] = float(price)
    out["price_is_prev_close"] = price_is_prev_close
    return out


@router.delete("/api/v1/candidates/{code}", status_code=204, tags=["candidates"])
def api_candidates_delete(code: str):
    code = code.strip().upper()
    with db() as conn:
        deleted = delete_candidate(conn, code)
        conn.commit()
    if not deleted:
        raise HTTPException(
            status_code=404, detail="購入候補に登録されていません"
        )
    emit_event("candidate.deleted", code=code)
    return None


def _broker_out(name, counts):
    return dict(
        name=name,
        holdings=counts["holdings"],
        buy_lots=counts["buy_lots"],
        sales=counts["sales"],
        holding_events=counts["holding_events"],
    )


def _raise_broker_not_found():
    raise HTTPException(
        status_code=404, detail="証券会社が登録されていません"
    )


def _raise_broker_duplicate():
    raise HTTPException(
        status_code=409,
        detail="この証券会社はすでに登録されています",
    )


@router.get("/api/v1/brokers", response_model=list[BrokerOut], tags=["brokers"])
def api_brokers_list():
    with db() as conn:
        rows = list_brokers(conn)
    return [_broker_out(r["name"], r["references"]) for r in rows]


@router.post("/api/v1/brokers", status_code=201, response_model=BrokerOut, tags=["brokers"])
def api_brokers_create(payload: BrokerIn):
    name = payload.name
    with db() as conn:
        if broker_exists(conn, name):
            _raise_broker_duplicate()
        create_broker(conn, name)
        conn.commit()
        counts = broker_reference_counts(conn, name)
    emit_event("broker.added", name=name)
    return _broker_out(name, counts)


@router.put("/api/v1/brokers/{name}", response_model=BrokerOut, tags=["brokers"])
def api_brokers_rename(name: str, payload: BrokerIn):
    new_name = payload.name
    with db() as conn:
        if not broker_exists(conn, name):
            _raise_broker_not_found()
        if new_name != name and broker_exists(conn, new_name):
            _raise_broker_duplicate()
        rename_broker(conn, name, new_name)
        conn.commit()
        counts = broker_reference_counts(conn, new_name)
    emit_event("broker.renamed", name=name, new_name=new_name)
    return _broker_out(new_name, counts)


@router.delete("/api/v1/brokers/{name}", status_code=204, tags=["brokers"])
def api_brokers_delete(name: str):
    with db() as conn:
        if not broker_exists(conn, name):
            _raise_broker_not_found()
        counts = broker_reference_counts(conn, name)
        if any(counts.values()):
            raise HTTPException(
                status_code=409,
                detail=(
                    f"証券会社「{name}」は使用中のため削除できませんでした"
                    f"（{broker_reference_summary(counts)}）"
                ),
            )
        delete_broker(conn, name)
        conn.commit()
    emit_event("broker.deleted", name=name)
    return None
