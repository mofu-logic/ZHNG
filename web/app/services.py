"""売買・マスタ・購入候補のサービス層へのファサード。

画面と JSON API (/api/v1) が共有する書き込み／読み出しロジックは、
関心事ごとに分割したモジュール（derivation／derivation_trace／brokers／benefits／
candidates／import_parsing／linkage／legacy_linkage／
baseline_placement／stock_events／stock_transfers／corrections／
delete_previews／baseline_corrections／trades）に置く.このモジュールはそれらを再エクスポートし、
従来の app.services 経由の import を1か所に集約する。

実体のロジックと依存関係は各分割先モジュールが持ち、この
モジュール自体は新しいロジックを持たない。関数は接続済みの
conn を受け取り、呼び出し側がコミットする、という約束は
分割先モジュールの関数についても変わらない。
"""

from app.core.derivation import (
    derive_state as derive_state,
)

from app.core.derivation_trace import (
    _delete_preview_dict as _delete_preview_dict,
    _derived_prefix_before_event as _derived_prefix_before_event,
    _simulated_voided as _simulated_voided,
)

from app.core.brokers import (
    BROKER_REFERENCE_LABELS as BROKER_REFERENCE_LABELS,
    BROKER_REFERENCE_TABLES as BROKER_REFERENCE_TABLES,
    _nonzero_broker_references as _nonzero_broker_references,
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
    BENEFIT_STATUSES as BENEFIT_STATUSES,
    BENEFIT_STATUS_TRANSITIONS as BENEFIT_STATUS_TRANSITIONS,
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
    normalize_industry as normalize_industry,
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
    _IMPORT_INT_FIELDS as _IMPORT_INT_FIELDS,
    ImportFormatError as ImportFormatError,
    ImportRowError as ImportRowError,
    decode_import_text as decode_import_text,
    parse_import_row as parse_import_row,
    resolve_import_rows as resolve_import_rows,
)

from app.core.linkage import (
    _KEY_WHERE as _KEY_WHERE,
    BaselineChoiceRequired as BaselineChoiceRequired,
    ExecutionConflictError as ExecutionConflictError,
    LinkageError as LinkageError,
    _baseline_choice as _baseline_choice,
    _derive_key_upto as _derive_key_upto,
    _effective_baseline_shares as _effective_baseline_shares,
    _effective_baseline_state as _effective_baseline_state,
    _effective_buy_executed as _effective_buy_executed,
    _ensure_starting_baseline as _ensure_starting_baseline,
    _has_legacy_events as _has_legacy_events,
    _has_new_model_events as _has_new_model_events,
    _holding_row_key as _holding_row_key,
    _holding_state as _holding_state,
    _is_fully_executed as _is_fully_executed,
    _key_events as _key_events,
    _rebuild_key as _rebuild_key,
    _record_baseline_event as _record_baseline_event,
    _record_delta_event as _record_delta_event,
    _require_baseline_choice as _require_baseline_choice,
    _trade_delta_events as _trade_delta_events,
    _upsert_stock as _upsert_stock,
    _validate_broker as _validate_broker,
    _validate_execution as _validate_execution,
    _void_trade_delta_events as _void_trade_delta_events,
    buy_linkage_applies as buy_linkage_applies,
    derive_trade_status as derive_trade_status,
    final_buy_status as final_buy_status,
    get_holding as get_holding,
    list_holding_events as list_holding_events,
    upsert_stock_info as upsert_stock_info,
)

from app.core.legacy_linkage import (
    _adjust_starting_baseline as _adjust_starting_baseline,
    _baseline_adjusted_state as _baseline_adjusted_state,
    _convert_legacy_key as _convert_legacy_key,
    _converted_event_plan as _converted_event_plan,
    _delete_legacy_trade as _delete_legacy_trade,
    _jst_date as _jst_date,
    _legacy_linkage_event as _legacy_linkage_event,
    _starting_baseline as _starting_baseline,
    _trade_row_for_event as _trade_row_for_event,
)

from app.core.baseline_placement import (
    _place_baseline_on_key as _place_baseline_on_key,
    align_holding as align_holding,
    apply_import_baseline as apply_import_baseline,
    create_holding as create_holding,
)

from app.core.stock_events import (
    _STOCK_EVENT_KINDS as _STOCK_EVENT_KINDS,
    _derived_state_before_event as _derived_state_before_event,
    _fmt_event_amount as _fmt_event_amount,
    _fold_transfer_group as _fold_transfer_group,
    _fraction_to_decimal as _fraction_to_decimal,
    _key_label as _key_label,
    _ratio_fraction as _ratio_fraction,
    _ratio_fraction_exact as _ratio_fraction_exact,
    _state_after_incoming as _state_after_incoming,
    _stock_event_fraction_and_profit as _stock_event_fraction_and_profit,
    _stock_event_group as _stock_event_group,
    _stock_event_keys as _stock_event_keys,
    _stock_event_state_before as _stock_event_state_before,
    _validate_account_type_value as _validate_account_type_value,
    create_other_acquisition_stock_event as create_other_acquisition_stock_event,
    create_stock_event as create_stock_event,
    delete_stock_event as delete_stock_event,
    list_stock_events as list_stock_events,
    preview_delete_stock_event as preview_delete_stock_event,
)

from app.core.stock_transfers import (
    _insert_transfer_event as _insert_transfer_event,
    _pair_after_states as _pair_after_states,
    _record_transfer_pair as _record_transfer_pair,
    create_code_change_stock_event as create_code_change_stock_event,
    create_transfer_stock_event as create_transfer_stock_event,
)

from app.core.baseline_corrections import (
    _baseline_event_or_none as _baseline_event_or_none,
    _effective_baseline_dates as _effective_baseline_dates,
    apply_baseline_correction as apply_baseline_correction,
    preview_baseline_correction as preview_baseline_correction,
)

from app.core.corrections import (
    _CORRECTION_MERGE_FIELDS as _CORRECTION_MERGE_FIELDS,
    _apply_correction as _apply_correction,
    _derived_avg_before_event as _derived_avg_before_event,
    _effective_events_from_list as _effective_events_from_list,
    _effective_trade_events as _effective_trade_events,
    _merge_corrections as _merge_corrections,
    _prepare_correction as _prepare_correction,
    _preview_correction as _preview_correction,
    _recalculate_sale_profit as _recalculate_sale_profit,
    _simulated_converted_key_events as _simulated_converted_key_events,
    apply_buy_correction as apply_buy_correction,
    apply_sale_correction as apply_sale_correction,
    correction_dialog_defaults as correction_dialog_defaults,
    preview_buy_correction as preview_buy_correction,
    preview_sale_correction as preview_sale_correction,
)

from app.core.delete_previews import (
    _preview_delete_trade as _preview_delete_trade,
    preview_delete_buy as preview_delete_buy,
    preview_delete_sale as preview_delete_sale,
)

from app.core.trades import (
    _apply_buy_delta as _apply_buy_delta,
    _apply_sale_delta as _apply_sale_delta,
    _execution_totals as _execution_totals,
    _point_in_time_state as _point_in_time_state,
    _validate_execution_addition as _validate_execution_addition,
    add_buy_execution as add_buy_execution,
    add_sale_execution as add_sale_execution,
    cancel_buy as cancel_buy,
    cancel_sale as cancel_sale,
    create_buy as create_buy,
    create_sale as create_sale,
    delete_buy as delete_buy,
    delete_sale as delete_sale,
)

