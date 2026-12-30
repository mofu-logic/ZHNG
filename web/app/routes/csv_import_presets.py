"""CSVインポートのカラム設定の名前付き保存のルート（Issue #914）。

/api/v1/csv-import-presets。一覧・名前をつけて保存・上書き保存・
名前変更・削除と、先頭データ行の対応付けプレビュー。
初回の自動保存はインポート側（holdings / investment_trusts）が
取り込み実行後に行う。
"""
import json

from fastapi import APIRouter, File, Form, HTTPException, UploadFile

from app.core.csv_import_presets import (
    PresetDuplicateError,
    PresetNotFound,
    PresetValidationError,
    create_preset,
    delete_preset,
    field_labels,
    list_presets,
    rename_preset,
    update_preset,
    validate,
)
from app.core.import_parsing import (
    ImportFormatError,
    decode_import_text,
    preview_import_first_row,
)
from app.db import db
from app.observability import emit_event
from app.schemas import (
    CsvImportPresetIn,
    CsvImportPresetOut,
    CsvImportPresetRenameIn,
    CsvImportPresetUpdateIn,
)

router = APIRouter()

_NOT_FOUND = "カラム設定が見つかりません。画面を再読み込みしてください"


def _raise(exc):
    if isinstance(exc, PresetNotFound):
        raise HTTPException(status_code=404, detail=_NOT_FOUND) from exc
    if isinstance(exc, PresetDuplicateError):
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    raise HTTPException(status_code=422, detail=str(exc)) from exc


@router.get("/api/v1/csv-import-presets",
            response_model=list[CsvImportPresetOut],
            tags=["csv-import-presets"])
def api_csv_import_presets_list(kind: str):
    with db() as conn:
        try:
            return list_presets(conn, kind)
        except PresetValidationError as e:
            _raise(e)


@router.post("/api/v1/csv-import-presets", status_code=201,
             response_model=CsvImportPresetOut,
             tags=["csv-import-presets"])
def api_csv_import_presets_create(payload: CsvImportPresetIn):
    with db() as conn:
        try:
            item = create_preset(
                conn, kind=payload.kind, name=payload.name,
                mapping=payload.mapping,
                has_header=payload.has_header, broker=payload.broker)
        except (PresetDuplicateError, PresetValidationError) as e:
            _raise(e)
    emit_event("csv_import_preset.created",
               kind=item["kind"], name=item["name"])
    return item


@router.put("/api/v1/csv-import-presets/{preset_id}",
            response_model=CsvImportPresetOut,
            tags=["csv-import-presets"])
def api_csv_import_presets_update(
        preset_id: int, payload: CsvImportPresetUpdateIn):
    with db() as conn:
        try:
            item = update_preset(
                conn, preset_id, mapping=payload.mapping,
                has_header=payload.has_header, broker=payload.broker)
        except (PresetNotFound, PresetValidationError) as e:
            _raise(e)
    emit_event("csv_import_preset.updated",
               kind=item["kind"], name=item["name"])
    return item


@router.patch("/api/v1/csv-import-presets/{preset_id}",
              response_model=CsvImportPresetOut,
              tags=["csv-import-presets"])
def api_csv_import_presets_rename(
        preset_id: int, payload: CsvImportPresetRenameIn):
    with db() as conn:
        try:
            item = rename_preset(conn, preset_id, payload.name)
        except (PresetNotFound, PresetDuplicateError,
                PresetValidationError) as e:
            _raise(e)
    emit_event("csv_import_preset.renamed",
               kind=item["kind"], name=item["name"])
    return item


@router.delete("/api/v1/csv-import-presets/{preset_id}",
               status_code=204, tags=["csv-import-presets"])
def api_csv_import_presets_delete(preset_id: int):
    with db() as conn:
        try:
            item = delete_preset(conn, preset_id)
        except PresetNotFound as e:
            _raise(e)
    emit_event("csv_import_preset.deleted",
               kind=item["kind"], name=item["name"])
    return None


@router.post("/api/v1/csv-import-presets/preview",
             tags=["csv-import-presets"])
def api_csv_import_presets_preview(
    file: UploadFile = File(...),
    kind: str = Form(...),
    mapping: str = Form(...),
    has_header: bool | None = Form(None),
):
    """先頭データ行の対応付けプレビュー（位置ずれの任意確認）。

    取り込みはしない。カラムが合わない場合は不足している
    ヘッダ名・範囲外の列番号を示して422で止める。
    """
    try:
        parsed = json.loads(mapping)
    except ValueError:
        raise HTTPException(
            status_code=422,
            detail="カラム設定を読み取れませんでした")
    if not isinstance(parsed, dict):
        raise HTTPException(
            status_code=422,
            detail="カラム設定を読み取れませんでした")
    try:
        _, cleaned, _ = validate(kind, "プレビュー", parsed, "証券会社")
    except PresetValidationError as e:
        _raise(e)
    file.file.seek(0)
    text = decode_import_text(file.file.read())
    if text is None:
        raise HTTPException(
            status_code=422,
            detail="ファイルを UTF-8 / Shift_JIS として"
            "読み取れませんでした")
    try:
        cells, header_skipped = preview_import_first_row(
            text, cleaned, has_header=has_header)
    except ImportFormatError as e:
        raise HTTPException(status_code=422, detail=str(e)) from e
    labels = field_labels(kind)
    return {
        "header_skipped": header_skipped,
        "items": [
            {"field": field, "label": labels[field],
             "spec": cleaned[field], "value": cells.get(field)}
            for field in cleaned
        ],
    }
