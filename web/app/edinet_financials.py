"""EDINET開示書類の財務系列の抽出（Issue #432 PR2、#437）。

解析サービス側（analysis-index）が書類CSV（type=5）を取得・抽出し、
解析用DBへキャッシュする。web側（AI相談ツール）は解析用DBへ
銘柄コードで問い合わせるだけとし、APIキーをwebに渡さない。
抽出はオンデマンドで、ジョブ表（edinet_financial_jobs）経由で
依頼を受け、常駐ループと並行して処理する。

関心事ごとの実体は分割先モジュールに置く。
- 項目キーと候補要素IDの対応表: edinet_financial_items.py
- 書類CSVの解析: edinet_financial_csv.py
- 対象書類の選定: edinet_financial_selection.py
- スキーマ・キャッシュ・抽出依頼: edinet_financial_store.py
- 期間系列の組み立て: edinet_financial_periods.py
- 抽出ジョブの処理: edinet_financial_jobs.py

このモジュールは分割先の名前を再エクスポートして従来の
import 経路を保つ。テストが差し替える境界（httpx／emit_event）は
ここに置き、ジョブ処理へは呼び出し時点でこのモジュールの名前を
渡す。ログ・例外・reason にAPIキー、Subscription-Key、
クエリ付きURL、DB接続URL／パスワードを含めない。
"""

import httpx

from app.edinet_financial_csv import (
    extract_main_csv as extract_main_csv,
    parse_financial_csv as parse_financial_csv,
)
from app.edinet_financial_jobs import (
    DEFAULT_INTERVAL_SECONDS as _DEFAULT_INTERVAL_SECONDS,
    FINANCIAL_LOCK_KEY as FINANCIAL_LOCK_KEY,
    process_pending_jobs as _process_pending_jobs_impl,
)
from app.edinet_financial_selection import (
    select_target_documents as select_target_documents,
)
from app.edinet_financial_store import (
    ensure_financial_schema as ensure_financial_schema,
    get_cached_series as get_cached_series,
    request_extraction as request_extraction,
)
from app.observability import emit_event

__all__ = [
    "FINANCIAL_LOCK_KEY", "ensure_financial_schema", "extract_main_csv",
    "get_cached_series", "parse_financial_csv", "process_pending_jobs",
    "request_extraction", "select_target_documents",
]


async def process_pending_jobs(*, db=None, api_key=None,
                               interval_seconds=_DEFAULT_INTERVAL_SECONDS,
                               sleep=None):
    """解析サービス側のジョブ処理。待機中の依頼をすべて処理する。"""
    return await _process_pending_jobs_impl(
        db=db, api_key=api_key, interval_seconds=interval_seconds,
        sleep=sleep, httpx_module=httpx, emit_event=emit_event)
