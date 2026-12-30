"""投資信託のルート（/api/v1/investment-trusts、Issue #90）。

書き込みは画面もこのAPIを通す。金額そのものはログに残さず、
ファンド名と証券会社だけを記録する（資産項目と同じ作法）。
"""
import json

from fastapi import APIRouter, File, Form, HTTPException, UploadFile

from app.core.brokers import broker_exists
from app.core.csv_import_presets import (
    PresetDuplicateError,
    PresetValidationError,
    check_name_available,
    create_preset,
)
from app.core.import_parsing import ImportFormatError
from app.core.investment_trusts import (
    IMPORT_FIELDS,
    InvestmentTrustDuplicateError,
    InvestmentTrustNotFound,
    create_investment_trust,
    delete_investment_trust,
    import_investment_trusts_csv,
    list_investment_trusts,
    update_investment_trust,
)
from app.db import db
from app.observability import emit_event
from app.schemas import (
    InvestmentTrustImportOut,
    InvestmentTrustIn,
    InvestmentTrustListOut,
    InvestmentTrustOut,
)

router = APIRouter()


def _require_registered_broker(conn, broker):
    broker = (broker or "").strip()
    if not broker:
        raise HTTPException(
            status_code=422,
            detail="証券会社を指定してください")
    if not broker_exists(conn, broker):
        raise HTTPException(
            status_code=422,
            detail="証券会社が登録されていません。"
            "設定画面で証券会社を登録してください")
    return broker


def _raise_not_found():
    raise HTTPException(
        status_code=404,
        detail="投資信託が登録されていません。"
        "画面を再読み込みしてください")


@router.get("/api/v1/investment-trusts",
            response_model=InvestmentTrustListOut,
            tags=["investment-trusts"])
def api_investment_trusts_list():
    with db() as conn:
        return list_investment_trusts(conn)


@router.post("/api/v1/investment-trusts", status_code=201,
             response_model=InvestmentTrustOut,
             tags=["investment-trusts"])
def api_investment_trusts_create(payload: InvestmentTrustIn):
    with db() as conn:
        broker = _require_registered_broker(conn, payload.broker)
        try:
            item = create_investment_trust(
                conn, fund_name=payload.fund_name, broker=broker,
                account_type=payload.account_type,
                distribution_course=payload.distribution_course,
                units=payload.units,
                base_price_yen=payload.base_price_yen,
                avg_acquisition_amount_yen=(
                    payload.avg_acquisition_amount_yen),
                monthly_distribution_yen=(
                    payload.monthly_distribution_yen),
            )
        except InvestmentTrustDuplicateError as e:
            raise HTTPException(status_code=409, detail=str(e)) from e
    emit_event("investment_trust.created",
               fund_name=item["fund_name"], broker=item["broker"])
    return item


@router.put("/api/v1/investment-trusts/{item_id}",
            response_model=InvestmentTrustOut,
            tags=["investment-trusts"])
def api_investment_trusts_update(item_id: int,
                                 payload: InvestmentTrustIn):
    with db() as conn:
        broker = _require_registered_broker(conn, payload.broker)
        try:
            item = update_investment_trust(
                conn, item_id, fund_name=payload.fund_name,
                broker=broker, account_type=payload.account_type,
                distribution_course=payload.distribution_course,
                units=payload.units,
                base_price_yen=payload.base_price_yen,
                avg_acquisition_amount_yen=(
                    payload.avg_acquisition_amount_yen),
                monthly_distribution_yen=(
                    payload.monthly_distribution_yen),
            )
        except InvestmentTrustNotFound:
            _raise_not_found()
        except InvestmentTrustDuplicateError as e:
            raise HTTPException(status_code=409, detail=str(e)) from e
    emit_event("investment_trust.updated",
               fund_name=item["fund_name"], broker=item["broker"])
    return item


@router.delete("/api/v1/investment-trusts/{item_id}",
               status_code=204, tags=["investment-trusts"])
def api_investment_trusts_delete(item_id: int):
    with db() as conn:
        try:
            item = delete_investment_trust(conn, item_id)
        except InvestmentTrustNotFound:
            _raise_not_found()
    emit_event("investment_trust.deleted",
               fund_name=item["fund_name"], broker=item["broker"])
    return None


@router.post("/api/v1/investment-trusts/import",
             response_model=InvestmentTrustImportOut,
             tags=["investment-trusts"])
def api_investment_trusts_import(
    file: UploadFile = File(...),
    fund_name_col: str = Form(...),
    account_type_col: str | None = Form(None),
    units_col: str | None = Form(None),
    base_price_col: str | None = Form(None),
    avg_acquisition_amount_col: str | None = Form(None),
    broker: str | None = Form(None),
    has_header: bool | None = Form(None),
    save_preset_name: str | None = Form(None),
):
    # 分配金の取扱い・分配金・データ更新日の列対応付けは無い
    # （#655）。旧クライアントが送っても受け付けず無視する。
    specs = {
        "fund_name": fund_name_col,
        "account_type": account_type_col,
        "units": units_col,
        "base_price_yen": base_price_col,
        "avg_acquisition_amount_yen": (
            avg_acquisition_amount_col),
    }
    mapping = {
        field: specs[field].strip()
        for field in IMPORT_FIELDS
        if specs[field] and specs[field].strip()
    }
    if "fund_name" not in mapping:
        raise HTTPException(
            status_code=422,
            detail="ファンド名の列（fund_name_col）が必要です")
    preset_name = (save_preset_name or "").strip()
    file.file.seek(0)
    raw = file.file.read()
    with db() as conn:
        broker = _require_registered_broker(conn, broker)
        if preset_name:
            try:
                preset_name = check_name_available(
                    conn, "investment_trusts", preset_name)
            except PresetDuplicateError as e:
                raise HTTPException(
                    status_code=409, detail=str(e)) from e
            except PresetValidationError as e:
                raise HTTPException(
                    status_code=422, detail=str(e)) from e
        try:
            result = import_investment_trusts_csv(
                conn, raw, mapping, broker, has_header=has_header)
        except ImportFormatError as e:
            raise HTTPException(status_code=422, detail=str(e)) from e
        # 名前を入れてインポートが実行できたときだけ自動保存
        # （Issue #914 判断点2。ファイル単位の失敗では保存しない）。
        result["saved_preset"] = (
            create_preset(
                conn, kind="investment_trusts", name=preset_name,
                mapping=mapping,
                has_header=bool(result["header_skipped"]),
                broker=broker)
            if preset_name else None)
    emit_event(
        "investment_trust.imported",
        severity="WARNING" if result["failures"] else "INFO",
        broker=broker, imported=result["imported"],
        failed=result["failed"],
        header_skipped=result["header_skipped"],
        failures=json.dumps(result["failures"], ensure_ascii=False),
    )
    return result
