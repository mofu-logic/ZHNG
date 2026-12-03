"""保有系ルート（/api/v1 の holdings / stock-events /
holding-events 訂正系）。

main.py から分割した保有・銘柄イベント・保有状態の訂正系の
ハンドラと、その専用ヘルパーを APIRouter としてここに置く
（#78 単位2b-1）。main.py 側の基盤系には依存しない。訂正系の
共通ヘルパーと銘柄名解決は routes/trades.py から、行シリア
ライザは routes/serializers.py から import する。
"""
import asyncio
from datetime import date, datetime

from fastapi import APIRouter, File, Form, HTTPException, UploadFile

from app.config import JST
from app.db import db
from app.formatting import fnum
from app.observability import emit_event
from app.routes.pages import _prev_trading_date
from app.routes.serializers import (
    _date_out,
    _holding_event_out,
    _holding_out,
)
from app.routes.trades import (
    _apply_correction_endpoint,
    _preview_correction,
    _resolve_trade_name,
)
from app.schemas import (
    BaselineCorrectionIn,
    CorrectionPreviewOut,
    HoldingAlignIn,
    HoldingEventOut,
    HoldingImportDiscrepancyOut,
    HoldingImportFailureOut,
    HoldingImportOut,
    HoldingIn,
    HoldingOut,
    StockEventIn,
)
from app.services import (
    IMPORT_FIELDS,
    ImportFormatError,
    ImportRowError,
    LinkageError,
    align_holding,
    apply_baseline_correction,
    apply_import_baseline,
    create_code_change_stock_event,
    create_holding,
    create_other_acquisition_stock_event,
    create_stock_event,
    create_transfer_stock_event,
    decode_import_text,
    delete_stock_event,
    get_holding,
    list_holding_events,
    parse_import_row,
    preview_baseline_correction,
    preview_delete_stock_event,
    resolve_import_rows,
    upsert_stock_info,
)
from app.yahoo import fetch_one_quote

router = APIRouter()


@router.post("/api/v1/holding-events/{event_id}/correction-preview",
          response_model=CorrectionPreviewOut, tags=["holdings"])
def api_holding_event_correction_preview(event_id: int, payload: BaselineCorrectionIn):
    return _preview_correction(
        preview_baseline_correction, event_id, payload,
        not_found_detail="holding event not found")

@router.post("/api/v1/holding-events/{event_id}/corrections", status_code=204,
          tags=["holdings"])
def api_holding_event_correction_apply(event_id: int, payload: BaselineCorrectionIn):
    return _apply_correction_endpoint(
        apply_baseline_correction, event_id, payload,
        not_found_detail="holding event not found",
        event_name="holding.baseline_corrected")

@router.post("/api/v1/holdings", status_code=201, response_model=HoldingOut, tags=["holdings"])
def api_holdings_create(payload: HoldingIn):
    code = payload.code.strip().upper()
    fetched = None
    with db() as conn:
        known = conn.execute(
            "SELECT 1 FROM stocks WHERE code = %s", (code,)
        ).fetchone()
    if known is None:
        # A code the stock master does not know yet is fetched from
        # Yahoo first, like purchase-candidate registration and
        # linked buys; when the fetch fails nothing is registered.
        try:
            market, name, price, fields = asyncio.run(fetch_one_quote(code, allow_no_price=True))
        except RuntimeError as e:
            raise HTTPException(
                status_code=502,
                detail=f"銘柄情報を取得できませんでした: {e}",
            )
        fetched = (name or code, market)
    with db() as conn:
        if fetched is not None:
            upsert_stock_info(conn, code, fetched[0], fetched[1])
        row = create_holding(
            conn, code=code, account_type=payload.account_type,
            avg_price=payload.avg_price, shares=payload.shares,
        )
        conn.commit()
        if row is not None:
            out = _holding_out(get_holding(conn, row["id"]))
        else:
            # A 0-share registration is a 0-share baseline: no
            # holding row remains, so the response is built from
            # the request itself.
            stock = conn.execute(
                "SELECT name FROM stocks WHERE code = %s", (code,)
            ).fetchone()
            out = dict(
                id=0, code=code,
                name=stock["name"] if stock else None,
                account_type=payload.account_type,
                avg_price=None, shares=0, broker=None,
            )
    emit_event("holding.added", id=out["id"], code=code,
               account_type=payload.account_type)
    return out

def _require_registered_broker(broker):
    """The broker a holdings import is scoped to (spec 3.5): it
    is required and must be registered in the brokers master.
    Returns the stripped name; a missing or unregistered broker
    is a 422."""
    broker = (broker or "").strip()
    if not broker:
        raise HTTPException(
            status_code=422,
            detail="証券会社（broker）を指定してください",
        )
    with db() as conn:
        registered = conn.execute(
            "SELECT 1 FROM brokers WHERE name = %s", (broker,)
        ).fetchone()
    if registered is None:
        raise HTTPException(
            status_code=422,
            detail="証券会社が登録されていません。"
            "設定画面で証券会社を登録してください",
        )
    return broker

def _import_baseline_date(as_of_kind, as_of_date):
    """The baseline date for a holdings import, from the as-of
    branch the user picked (spec 3.5): the previous business day
    by default, today, or an explicit date (never in the future).
    An unknown branch, a missing date or a future date is a 422."""
    today = datetime.now(JST).date()
    kind = (as_of_kind or "prev_business_day").strip()
    if kind == "prev_business_day":
        return _prev_trading_date(today, None)
    if kind == "today":
        return today
    if kind == "date":
        raw = (as_of_date or "").strip()
        if not raw:
            raise HTTPException(
                status_code=422,
                detail="日付を指定する場合は as_of_date が必要です",
            )
        try:
            baseline_date = date.fromisoformat(raw)
        except ValueError:
            raise HTTPException(
                status_code=422,
                detail="as_of_date は YYYY-MM-DD 形式で指定してください",
            )
        if baseline_date > today:
            raise HTTPException(
                status_code=422,
                detail="as_of_date に未来の日付は指定できません",
            )
        return baseline_date
    raise HTTPException(
        status_code=422,
        detail="as_of_kind は prev_business_day / today / date"
        " のいずれかを指定してください",
    )

@router.post("/api/v1/holdings/import", response_model=HoldingImportOut, tags=["holdings"])
def api_holdings_import(
    file: UploadFile = File(...),
    code_col: str = Form(...),
    account_type_col: str | None = Form(None),
    avg_price_col: str | None = Form(None),
    shares_col: str | None = Form(None),
    broker: str | None = Form(None),
    as_of_kind: str | None = Form(None),
    as_of_date: str | None = Form(None),
):
    broker = _require_registered_broker(broker)
    baseline_date = _import_baseline_date(as_of_kind, as_of_date)
    specs = {
        "code": code_col,
        "account_type": account_type_col,
        "avg_price": avg_price_col,
        "shares": shares_col,
    }
    mapping = {
        field: specs[field].strip()
        for field in IMPORT_FIELDS
        if specs[field] and specs[field].strip()
    }
    if "code" not in mapping:
        raise HTTPException(
            status_code=422, detail="銘柄コードの列（code_col）が必要です"
        )
    file.file.seek(0)
    text = decode_import_text(file.file.read())
    if text is None:
        raise HTTPException(
            status_code=422,
            detail="ファイルを UTF-8 / Shift_JIS として読み取れませんでした",
        )
    try:
        rows = resolve_import_rows(text, mapping)
    except ImportFormatError as e:
        raise HTTPException(status_code=422, detail=str(e))
    baselines = 0
    failures = []
    discrepancies = []
    for number, cells in rows:
        if "shares" not in mapping:
            # Shares are the core of a baseline: without a mapping
            # for them no row can be imported at all.
            failures.append(HoldingImportFailureOut(
                row=number, reason="株数の対応付け（shares_col）がありません"))
            continue
        try:
            values = parse_import_row(cells)
        except ImportRowError as e:
            failures.append(HoldingImportFailureOut(
                row=number, reason=str(e)))
            continue
        code, account_type = values["code"], values["account_type"]
        if "avg_price" not in values:
            # A baseline carries an absolute average price too:
            # without a mapping the row cannot be placed.
            failures.append(HoldingImportFailureOut(
                row=number,
                reason="平均取得単価の対応付け（avg_price_col）がありません"))
            continue
        with db() as conn:
            known = conn.execute(
                "SELECT 1 FROM stocks WHERE code = %s", (code,)
            ).fetchone()
        fetched = None
        if known is None:
            # Same path as the manual add: a code the stock master
            # does not know is fetched from Yahoo first; when the
            # fetch fails the row fails and nothing is registered.
            try:
                market, name, price, fields = asyncio.run(
                    fetch_one_quote(code, allow_no_price=True))
            except RuntimeError as e:
                failures.append(HoldingImportFailureOut(
                    row=number,
                    reason=f"銘柄情報を取得できませんでした: {e}"))
                continue
            fetched = (name or code, market)
        with db() as conn:
            if fetched is not None:
                upsert_stock_info(conn, code, fetched[0], fetched[1])
            before_shares = apply_import_baseline(
                conn, code=code, account_type=account_type,
                broker=broker, shares=values["shares"],
                avg_price=values["avg_price"],
                event_date=baseline_date,
            )
            conn.commit()
        baselines += 1
        if before_shares != values["shares"]:
            discrepancies.append(HoldingImportDiscrepancyOut(
                code=code, account_type=account_type,
                before_shares=before_shares,
                csv_shares=values["shares"]))
    result = HoldingImportOut(
        baselines=baselines, failed=len(failures),
        failures=failures, discrepancies=discrepancies,
    )
    emit_event("holding.imported", broker=broker,
               baselines=result.baselines, failed=result.failed)
    return result

@router.post("/api/v1/holdings/{id}/align", status_code=204, tags=["holdings"])
def api_holdings_align(id: int, payload: HoldingAlignIn):
    with db() as conn:
        outcome = align_holding(
            conn, id, shares=payload.shares, avg_price=payload.avg_price
        )
        if outcome == "ok":
            conn.commit()
    if outcome == "not_found":
        raise HTTPException(status_code=404, detail="holding not found")
    emit_event("holding.aligned", id=id, shares=payload.shares)
    return None

@router.post("/api/v1/stock-events", status_code=201, tags=["stock-events"])
def api_stock_events_create(payload: StockEventIn):
    if payload.kind in ("transfer", "reprice"):
        if payload.from_account_type is None \
                or payload.to_account_type is None \
                or payload.shares is None:
            raise HTTPException(
                status_code=422,
                detail="移管元・移管先の口座と株数が必要です")
        try:
            with db() as conn:
                result = create_transfer_stock_event(
                    conn, code=payload.code,
                    from_account_type=payload.from_account_type,
                    from_broker=payload.from_broker,
                    to_account_type=payload.to_account_type,
                    to_broker=payload.to_broker,
                    shares=payload.shares,
                    event_date=payload.event_date,
                    source_type=payload.kind)
                conn.commit()
        except LinkageError as e:
            raise HTTPException(status_code=422, detail=str(e))
        emit_event("stock_event.created", id=result["id"],
                   code=result["code"], kind=result["kind"])
        return dict(
            id=result["id"], code=result["code"], kind=result["kind"],
            source_type=result["source_type"],
            event_group_id=result["event_group_id"],
            event_date=_date_out(result["event_date"]),
            used_price=fnum(result["used_price"]),
            used_price_date=_date_out(result["used_price_date"]),
        )
    if payload.kind == "code_change":
        if payload.new_code is None or payload.account_type is None \
                or payload.allocated_shares is None:
            raise HTTPException(
                status_code=422,
                detail="新しい銘柄コード・口座・割り当てられた株数が必要です")
        # The new code's name resolves like a trade's (master first,
        # Yahoo otherwise; a fetch failure aborts with 502).
        name, fetched = _resolve_trade_name(payload.new_code, None)
        try:
            with db() as conn:
                if fetched is not None:
                    upsert_stock_info(
                        conn, payload.new_code, fetched[0], fetched[1])
                result = create_code_change_stock_event(
                    conn, code=payload.code, new_code=payload.new_code,
                    account_type=payload.account_type,
                    broker=payload.broker,
                    event_date=payload.event_date,
                    allocated_shares=payload.allocated_shares)
                conn.commit()
        except LinkageError as e:
            raise HTTPException(status_code=422, detail=str(e))
        emit_event("stock_event.created", id=result["id"],
                   code=result["code"], kind=result["kind"])
        return dict(
            id=result["id"], code=result["code"], kind=result["kind"],
            source_type=result["source_type"],
            event_group_id=result["event_group_id"],
            event_date=_date_out(result["event_date"]),
            new_code=payload.new_code, name=name,
        )
    if payload.kind == "other_acquisition":
        if payload.account_type is None or payload.shares is None \
                or payload.price is None:
            raise HTTPException(
                status_code=422,
                detail="口座・株数・引き継いだ単価が必要です")
        try:
            with db() as conn:
                row = create_other_acquisition_stock_event(
                    conn, code=payload.code,
                    account_type=payload.account_type,
                    broker=payload.broker, shares=payload.shares,
                    price=payload.price, event_date=payload.event_date)
                conn.commit()
        except LinkageError as e:
            raise HTTPException(status_code=422, detail=str(e))
        emit_event("stock_event.created", id=row["id"], code=row["code"],
                   kind=row["kind"])
        return dict(
            id=row["id"], code=row["code"],
            account_type=row["account_type"], broker=row["broker"],
            kind=row["kind"], event_date=_date_out(row["event_date"]),
            shares=row["delta_shares"], price=fnum(row["price"]),
        )
    # 133a accepts ratio events (split / consolidation).
    if payload.kind != "ratio" or payload.ratio_from is None \
            or payload.ratio_to is None or payload.account_type is None:
        raise HTTPException(
            status_code=422,
            detail="種別は分割・併合（ratio）のみで、比率が必要です")
    try:
        with db() as conn:
            row = create_stock_event(
                conn, code=payload.code,
                account_type=payload.account_type, broker=payload.broker,
                event_date=payload.event_date,
                ratio_from=payload.ratio_from, ratio_to=payload.ratio_to,
                fraction_price=payload.fraction_price)
            conn.commit()
    except LinkageError as e:
        raise HTTPException(status_code=422, detail=str(e))
    emit_event("stock_event.created", id=row["id"], code=row["code"],
               kind=row["kind"])
    return dict(
        id=row["id"], code=row["code"], account_type=row["account_type"],
        broker=row["broker"], kind=row["kind"],
        event_date=_date_out(row["event_date"]),
        ratio=fnum(row["ratio"]), price=fnum(row["price"]),
    )

@router.post("/api/v1/stock-events/{event_id}/delete-preview",
          tags=["stock-events"])
def api_stock_events_delete_preview(event_id: int):
    with db() as conn:
        outcome, preview = preview_delete_stock_event(conn, event_id)
    if outcome == "not_found":
        raise HTTPException(status_code=404,
                            detail="stock event not found")
    return preview

@router.delete("/api/v1/stock-events/{event_id}", status_code=204,
            tags=["stock-events"])
def api_stock_events_delete(event_id: int):
    with db() as conn:
        outcome = delete_stock_event(conn, event_id)
        if outcome == "ok":
            conn.commit()
    if outcome == "not_found":
        raise HTTPException(status_code=404,
                            detail="stock event not found")
    emit_event("stock_event.deleted", id=event_id)
    return None

@router.get("/api/v1/holdings/{id}/events", response_model=list[HoldingEventOut], tags=["holdings"])
def api_holdings_events(id: int):
    with db() as conn:
        holding = get_holding(conn, id)
        if holding is not None:
            rows = list_holding_events(
                conn, holding["code"], holding["account_type"],
                holding["broker"],
            )
    if holding is None:
        raise HTTPException(status_code=404, detail="holding not found")
    return [_holding_event_out(r) for r in rows]
