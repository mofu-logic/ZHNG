"""売買・マスタ・購入候補のサービス層へのファサード。

画面と JSON API (/api/v1) が共有する書き込み／読み出しロジックは、
関心事ごとに分割したモジュール（brokers／benefits／judgments／
candidates／import_parsing／linkage／baseline_placement／
stock_events／stock_transfers／baseline_corrections／corrections／
delete_previews／trades）に置く.このモジュールはそれらを再エクスポートし、
従来の app.services 経由の import を1か所に集約する。

実体のロジックと依存関係は各分割先モジュールが持ち、この
モジュール自体は新しいロジックを持たない。関数は接続済みの
conn を受け取り、呼び出し側がコミットする、という約束は
分割先モジュールの関数についても変わらない。
"""

from app.core.brokers import (
    broker_exists as broker_exists,
    broker_reference_counts as broker_reference_counts,
    broker_reference_summary as broker_reference_summary,
    create_broker as create_broker,
    delete_broker as delete_broker,
    list_brokers as list_brokers,
    rename_broker as rename_broker,
)

from app.core.benefits import (
    BENEFIT_MEMO_FIELDS as BENEFIT_MEMO_FIELDS,
    apply_benefit_status_always as apply_benefit_status_always,
    apply_benefit_status_change as apply_benefit_status_change,
    current_benefit_status as current_benefit_status,
    validate_benefit_status_transition as validate_benefit_status_transition,
    benefit_deadline_alerts as benefit_deadline_alerts,
    benefit_memo_display_dates as benefit_memo_display_dates,
    delete_benefit as delete_benefit,
    get_benefit_memo_row as get_benefit_memo_row,
    industry_breakdown as industry_breakdown,
    industry_colors as industry_colors,
    industry_shades as industry_shades,
    list_benefit_memo_rows as list_benefit_memo_rows,
    update_benefit as update_benefit,
    upsert_benefit_memo as upsert_benefit_memo,
)

from app.core.judgments import (
    get_stock_judgment as get_stock_judgment,
    upsert_stock_judgment as upsert_stock_judgment,
)

from app.core.candidates import (
    candidate_exists as candidate_exists,
    candidates_at_target as candidates_at_target,
    delete_candidate as delete_candidate,
    list_candidate_rows as list_candidate_rows,
    register_candidate as register_candidate,
    update_candidate as update_candidate,
)

from app.core.import_parsing import (
    IMPORT_FIELDS as IMPORT_FIELDS,
    ImportFormatError as ImportFormatError,
    ImportRowError as ImportRowError,
    decode_import_text as decode_import_text,
    parse_import_row as parse_import_row,
    resolve_import_rows as resolve_import_rows,
)

from app.core.linkage import (
    BaselineChoiceRequired as BaselineChoiceRequired,
    ExecutionConflictError as ExecutionConflictError,
    LinkageError as LinkageError,
    buy_linkage_applies as buy_linkage_applies,
    derive_trade_status as derive_trade_status,
    get_holding as get_holding,
    list_holding_events as list_holding_events,
    upsert_stock_info as upsert_stock_info,
)

from app.core.baseline_placement import (
    align_holding as align_holding,
    apply_import_baseline as apply_import_baseline,
    create_holding as create_holding,
)

from app.core.stock_events import (
    create_other_acquisition_stock_event as create_other_acquisition_stock_event,
    create_stock_event as create_stock_event,
    delete_stock_event as delete_stock_event,
    list_stock_events as list_stock_events,
    preview_delete_stock_event as preview_delete_stock_event,
)

from app.core.stock_transfers import (
    create_code_change_stock_event as create_code_change_stock_event,
    create_transfer_stock_event as create_transfer_stock_event,
)

from app.core.baseline_corrections import (
    apply_baseline_correction as apply_baseline_correction,
    preview_baseline_correction as preview_baseline_correction,
)

from app.core.corrections import (
    apply_buy_correction as apply_buy_correction,
    apply_sale_correction as apply_sale_correction,
    correction_dialog_defaults as correction_dialog_defaults,
    preview_buy_correction as preview_buy_correction,
    preview_sale_correction as preview_sale_correction,
)

from app.core.delete_previews import (
    preview_delete_buy as preview_delete_buy,
    preview_delete_sale as preview_delete_sale,
)

from app.core.trades import (
    add_buy_execution as add_buy_execution,
    add_sale_execution as add_sale_execution,
    cancel_buy as cancel_buy,
    cancel_sale as cancel_sale,
    create_buy as create_buy,
    create_sale as create_sale,
    delete_buy as delete_buy,
    delete_sale as delete_sale,
)

__all__ = [
    "BENEFIT_MEMO_FIELDS", "BaselineChoiceRequired", "ExecutionConflictError",
    "IMPORT_FIELDS", "ImportFormatError", "ImportRowError", "LinkageError",
    "add_buy_execution", "add_sale_execution", "align_holding",
    "apply_baseline_correction", "apply_benefit_status_always",
    "apply_benefit_status_change", "apply_buy_correction",
    "apply_import_baseline", "apply_sale_correction",
    "benefit_deadline_alerts", "benefit_memo_display_dates", "broker_exists",
    "broker_reference_counts", "broker_reference_summary",
    "buy_linkage_applies", "cancel_buy", "cancel_sale", "candidate_exists",
    "candidates_at_target", "correction_dialog_defaults", "create_broker",
    "create_buy", "create_code_change_stock_event", "create_holding",
    "create_other_acquisition_stock_event", "create_sale",
    "create_stock_event", "create_transfer_stock_event",
    "current_benefit_status", "decode_import_text", "delete_benefit",
    "delete_broker", "delete_buy", "delete_candidate", "delete_sale",
    "delete_stock_event", "derive_trade_status", "get_benefit_memo_row",
    "get_holding", "get_stock_judgment", "industry_breakdown",
    "industry_colors", "industry_shades", "list_benefit_memo_rows",
    "list_brokers", "list_candidate_rows", "list_holding_events",
    "list_stock_events", "parse_import_row", "preview_baseline_correction",
    "preview_buy_correction", "preview_delete_buy", "preview_delete_sale",
    "preview_delete_stock_event", "preview_sale_correction",
    "register_candidate", "rename_broker", "resolve_import_rows",
    "update_benefit", "update_candidate", "upsert_benefit_memo",
    "upsert_stock_info", "upsert_stock_judgment",
    "validate_benefit_status_transition",
]
