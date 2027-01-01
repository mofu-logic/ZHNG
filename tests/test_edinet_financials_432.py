"""Issue #432 PR2: EDINET財務系列の抽出＋AI相談ツール。

仕様（Issue #432 PR2の範囲として合意した内容と、着手前検証
https://github.com/mofu-logic/ZHNG/issues/432#issuecomment-7609716212）:

1. 解析サービス側（edinet-index）で書類CSV（type=5）を取得・抽出し、
   解析用DBにキャッシュする。web側（相談ツール）は解析用DBへ
   銘柄コードで問い合わせるだけとし、APIキーをwebに渡さない。
2. 抽出はオンデマンド。ツール実行時にキャッシュが無い／古い場合、
   解析用DBのジョブ表へ依頼を入れ、解析サービスが処理する。ツールは
   短時間ポーリングして結果を待ち、間に合わなければ理由付きで
   「準備中」相当を返し相談を失敗にしない。古いキャッシュがある
   場合はそれを「更新中」と明示して返す。解析サービスの常駐ループ
   （初期構築・日次差分）とジョブ処理が競合しない設計にする。
3. 対象書類は有価証券報告書（120）と訂正（130）、半期報告書（160）と
   訂正（170）。訂正は parentDocID の系列で最新を優先し、訂正書類に
   無い項目は親書類の値で補う（訂正は一部項目だけの場合がある）。
   取下げ（withdrawalStatus）と縦覧期間外（legalStatus="0"）は除く。
   年度系列は前期併用で最大10年分、加えて直近の中間期
   （最新年度の期末より後の中間期だけ）。
4. 抽出項目は営業CF・投資CF・財務CF・設備投資（有形・無形）・
   減価償却費・売上高・営業利益・親会社株主帰属純利益・
   現金及び現金同等物残高・現金及び預金・純資産・株主資本・
   配当金支払額・有利子負債の構成要素（短期借入金・
   1年内返済予定長期借入金・長期借入金・1年内償還予定社債・社債）。
   連結を優先し、単体しか無い場合はその旨を明示する。重複行は
   排除する。単位は円で保持し、ツール返却は百万円＋単位明示。
   有利子負債は「行なし」と取得失敗を区別する（行が無い構成要素は
   0と断定せず「行なし」と示す）。
5. IFRS企業（jpigp_cor系）は当初未対応だったが、Issue #437で
   対応する。IFRSまわりの仕様は
   tests/test_edinet_financials_ifrs_437.py が正で、本ファイルの
   IFRS前提のテストもそちらに合わせて更新済み。
6. AI相談ツールは用途を細かく区切った専用ツール（銘柄コード引数）。
   既存トグル「Webの情報を参照する」に相乗りし、OFF時は従来と同一。
   最終フェーズには提供しない。ガイダンス（TOOL_CARD_GUIDANCE）に
   使い方を追加する。出典（EDINET、書類名、提出日、対象期間）を
   返却に含める。失敗時は理由を返し不足明示へ回す。
7. 利用者向け呼称は「開示書類の財務系列」とし、DESIGN.md 第12節に
   登録する（内部名を画面・文言に出さない）。docs現行化
   （ai-consultation.md、logs.md）。
8. ログは既存の型に合わせ、APIキー、Subscription-Key、クエリ付き
   URL、DB接続URL／パスワードを含めない。

本ファイルが固定する命名・配置の契約（実装担当への引き渡し）:

- 実体は新規モジュール ``web/app/edinet_financials.py``（解析
  サービス側の取得・抽出・キャッシュ・ジョブ処理と、web側からも
  使うキャッシュ参照・依頼のDB経路）と
  ``web/app/core/ai_edinet_financials.py``（web側ツールの
  ポーリングと整形）。ツール定義の正は
  ``app.core.ai_tool_definitions.TOOL_DEFINITIONS``、ディスパッチと
  ログは ``app.core.ai_tools.execute_tool`` 経由
  （イベント記録は既存の差し替え境界 ``app.core.ai_tools.emit_event``）。
- ツール名は ``get_edinet_financial_series``、引数は
  ``stock_code``（文字列、必須）だけ。ガイダンスはツール有効時のみ
  付く ``TOOL_CARD_GUIDANCE`` 側に入れ、``BASE_INSTRUCTION`` には
  入れない（OFF時のプロンプトを従来と同一に保つ）。最終フェーズの
  ``CALCULATE_TOOL_DEFINITIONS`` には入れない。
- ``edinet_financial_items.ITEM_ELEMENTS``: 項目キー→要素IDの対応表。
  キーは operating_cash_flow / investing_cash_flow /
  financing_cash_flow / capex_tangible / capex_intangible /
  depreciation_amortization / net_sales / operating_income /
  profit_attributable_to_owners / cash_and_cash_equivalents /
  cash_and_deposits / net_assets / shareholders_equity /
  dividends_paid / short_term_loans /
  current_portion_of_long_term_loans / long_term_loans /
  current_portion_of_bonds / bonds_payable。要素IDは検証結果の
  jppfs_cor 系（有利子負債の5要素は着手前検証の対象外のため、
  実装時に実物で確認し、ずれがあればテスト側も合わせて直すこと）。
- ``app.edinet_financial_csv.parse_financial_csv``
  ``(content: bytes) -> dict``: type=5 の本体CSV
  （UTF-16・タブ区切り、列は要素ID／項目名／コンテキストID／
  相対年度／連結・個別／期間・時点／ユニットID／単位／値）を
  抽出する純粋関数。返却は
  ``{"accounting_standard": "japanese"|"ifrs"|"unknown",
  "basis": "consolidated"|"non_consolidated"|None,
  "current": {項目キー: 円のint|None}, "prior": {...},
  "absent_items": [行の無い項目キー], "prior_absent_items": [...]}``。
  コンテキストは当期 CurrentYearDuration／CurrentYearInstant、
  前期 Prior1YearDuration／Prior1YearInstant、当中間期
  InterimDuration／InterimInstant、前中間期
  Prior1InterimDuration／Prior1InterimInstant を受ける。
  セグメント別（コンテキストIDの ``_...Member`` 接尾辞。ただし
  NonConsolidatedMember は単体の印として扱う）は除く。連結行が
  あれば連結だけを使い、無ければ単体を使う（混ぜない）。値「－」は
  行ありの None、行自体が無い項目は absent_items に入れる。
  同一の要素ID＋コンテキストの重複行は排除し、値が食い違う重複は
  理由付き ValueError。単位が JPY でない行は除く。jpigp_cor 系の
  行だけがあり日本基準の対象行が無ければ accounting_standard は
  "ifrs"、どちらも無ければ "unknown"。形式不正は理由付き
  ValueError。
- ``app.edinet_financial_csv.extract_main_csv``
  ``(zip_bytes: bytes) -> bytes``: type=5 のZIPから
  本体CSV（ファイル名に ``-asr-`` を含むもの。無ければ最大のCSV）
  を取り出す純粋関数。ZIPでない／CSVが無い場合は理由付き
  ValueError。
- ``app.edinet_financial_selection.select_target_documents``
  ``(documents) -> dict``: インデックスの
  書類dict列（search_edinet_documents と同じキー）から対象を選ぶ
  純粋関数。返却は ``{"annual": [{"document": doc,
  "fallback_documents": [親書類...]}, ...], "interim": 同形|None}``。
  annual は期末日の新しい順に最大10書類（前期併用で最大10年分、
  配当履歴は5年窓を繋いで最大14年分。#523で9書類から拡大）、
  同一期末では提出日時の新しい書類（訂正）を優先し、親書類は
  fallback_documents に新しい順で並べる。interim は最新年度の
  期末より後に終わる中間期のうち最新の1書類だけ（無ければ None）。
  csv_flag が偽・取下げ・縦覧期間外・期末日なしは除く。
- ``ensure_financial_schema(conn)``: 解析用DBに
  ``edinet_financial_series``（stock_code、period_kind
  （annual／interim）、period_start、period_end、basis、values
  （jsonb、円）、absent_items（jsonb）、source_doc_id、
  source_doc_description、source_submit_datetime、extracted_at。
  主キーは stock_code＋period_kind＋period_end）、
  ``edinet_financial_extractions``（stock_code 主キー、status
  （ok／ifrs／no_documents／failed）、reason、source_doc_ids
  （jsonb）、extracted_at）、``edinet_financial_jobs``（id、
  stock_code、status（pending／running／done／failed）、reason、
  requested_at、updated_at。同一銘柄の pending／running は1件だけ）
  を冪等に作る。本体Alembicには入れない。
  ``edinet_index.ensure_schema`` もこれらを作る（スキーマ作成の
  入口を1つに保つ）。
- ``get_cached_series(conn, stock_code) -> dict``: キャッシュと
  インデックスの対象書類を突き合わせ、返却は
  ``{"status": "ok"|"stale"|"missing"|"ifrs"|"no_documents"|
  "failed", "reason": str|None, "stock_code": 正規化済み,
  "annual": [期間dict...古い順、最大10], "interim": 期間dict|None,
  "job": ジョブdict|None}``。期間dictは period_start／period_end
  （date）、basis、values（円のint|None）、absent_items、source
  （doc_id／doc_description／submit_datetime）。対象書類の集合が
  抽出時の source_doc_ids と一致すれば ok（ifrs／no_documents も
  同様に確定状態として返す）、食い違えば stale（キャッシュが
  あれば併せて返す）、キャッシュも抽出記録も無ければ missing。
- ``request_extraction(conn, stock_code) -> dict``: ジョブ表へ依頼を
  入れる。pending／running があればそれを返し重複を作らない。
  failed／done の後は新しい依頼として pending に戻す。
- ``async process_pending_jobs(*, db=None, api_key=None,
  interval_seconds=DEFAULT_INTERVAL_SECONDS, sleep=None) -> dict``:
  解析サービス側のジョブ処理。db は接続ファクトリ（省略時は環境
  変数 ANALYSIS_DATABASE_URL）、api_key 省略時は環境変数
  EDINET_API_KEY（未設定なら理由付きスキップでジョブは残す）。
  返却は ``{"status": "ok"|"skipped"|"failed", "processed": int,
  "succeeded": int, "failed": int, "reason": str|None}``。
  ジョブの取り出しは行ロック（SKIP LOCKED）で競合を避け、
  running のまま古くなったジョブ（updated_at が10分超前）は
  再処理できる。全体の排他はインデックス取得とは別の
  アドバイザリロック（実体 ``app.edinet_financial_jobs`` の
  ``FINANCIAL_LOCK_KEY``、int、``app.edinet_index_fetch`` の
  ``ADVISORY_LOCK_KEY`` と異なる値。#615: 入口モジュールから
  再エクスポートしない）で、取れなければ
  理由付きスキップ。書類取得は
  ``https://api.edinet-fsa.go.jp/api/v2/documents/{doc_id}`` へ
  type=5 と Subscription-Key を付ける。HTTP 200 でも
  Content-Type が JSON の応答は失敗として扱う。取得・抽出の失敗は
  ジョブを failed にし理由を残す（キー等を含めない）。対象書類が
  無ければ no_documents、IFRSなら ifrs として確定し、ジョブは
  done にする。期間の組み立ては、当期の値を前期の値より優先し
  （同一期末ではその期の書類の当期が勝つ）、訂正書類に無い項目は
  親書類で補う。HTTP取得の差し替え境界は
  ``app.edinet_financials.httpx``（httpx.AsyncClient 経由）、
  ログは ``app.edinet_financials.emit_event`` 経由で
  edinet_financials.job_started（stock_code）／
  edinet_financials.job_finished（stock_code、status、periods）／
  edinet_financials.job_failed（severity=ERROR、stock_code、reason）。
- ``edinet_index.serve`` はジョブ処理を常駐ループと並行して回す
  （初期構築・日次差分の待ち時間にも処理する）。引数に
  ``job_poll_seconds``（既定5）と ``job_sleep``（省略時は
  asyncio.sleep）を足し、max_cycles 到達・終了時はジョブ側の
  タスクを止めてから戻る。ジョブ処理の失敗で常駐ループを落とさない。
- ``ai_edinet_financials.fetch_financial_series(stock_code, *,
  db=None, timeout_seconds=DEFAULT_POLL_TIMEOUT_SECONDS,
  poll_interval_seconds=DEFAULT_POLL_INTERVAL_SECONDS,
  sleep=None, monotonic=None) -> dict``: web側の入口。返却は
  ``{"status": "ok"|"stale"|"pending"|"ifrs"|"no_documents"|
  "unavailable"|"failed"|"invalid", "text": モデルへ返す文字列,
  "reason": str|None}``。db は接続ファクトリ（省略時は環境変数
  ANALYSIS_DATABASE_URL。未設定・接続不可は unavailable で理由付き、
  接続URL／パスワードを含めない）。キャッシュが無い／古い場合は
  request_extraction してからポーリングし、確定すればその結果、
  ジョブが failed になれば failed、時間切れでキャッシュがあれば
  stale（更新中と明示）、無ければ pending（準備中と明示）。
  sleep／monotonic は注入可能（既定は time.sleep／time.monotonic）。
  銘柄コードが不正（空・英数字4文字でない）なら invalid。
  どの状態でも例外は投げず、失敗・不足は「不足として明示し、
  推測で補わない」旨を含む文字列を返す。
- ``ai_edinet_financials.format_financial_series(result) -> str``:
  get_cached_series の結果をモデル向け文字列にする純粋関数。
  単位は百万円と明示し、項目×期間の表（Markdown）で年度系列と
  直近の中間期を示す。単体の期間はその旨を明示し、行なしの
  有利子負債構成要素は「行なし」、値が「－」の項目は「－」と示す。
  出典として EDINET・書類名・提出日・対象期間を含める。
- ツール実行ログは ``ai_tool.get_edinet_financial_series``
  イベントに consultation_id・success・stock_code・status を記録し、
  成功時（ok／stale／pending／ifrs／no_documents）は result_chars、
  失敗時（unavailable／failed／invalid）は severity=ERROR と
  reason を記録する。

実ネットワーク・実時刻には依存しない。CSVフィクスチャは検証結果の
形式に沿って合成し、実データの丸写しにしない。httpxはフェイク、
sleep／monotonic は注入する。解析用テストDBは TEST_DATABASE_URL の
DB名に "_analysis" を付けたDBをテスト側で作って使う。

既存テストへの影響: tests/test_ai_jgb_yield_427.py のツール名集合の
固定（5件）は本ツールの追加で更新が必要（実装担当が集合へ
get_edinet_financial_series を足す。それ以外の既存テストは
壊さないこと）。

Red の確認（想定）: 現行コードには edinet_financials／
ai_edinet_financials モジュールもツール定義もガイダンスも
DESIGN／docs の記載も無いため、各テストはモジュール不存在・
定義不存在・記載不存在で失敗する想定（OFF時プロンプトと
compose のガードだけは現行でも合格する回帰ガード）。
セットアップ由来のエラーでは失敗しないこと。
"""
import asyncio
import io
import json
import zipfile
from datetime import date, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import httpx
import psycopg
import pytest
from psycopg.conninfo import conninfo_to_dict, make_conninfo
from psycopg.rows import dict_row

import app.core.ai_tools as ai_tools
from app.core import ai_consultation as ac
from app.core.ai_tool_call_text import parse_text_tool_calls
from app.edinet_financial_csv import (
    extract_main_csv,
    parse_financial_csv,
)
from app.edinet_financial_jobs import FINANCIAL_LOCK_KEY
from app.edinet_financial_selection import select_target_documents
from app.edinet_index_fetch import ADVISORY_LOCK_KEY
from conftest import DB_AVAILABLE, TEST_DB_URL, scratch_db_url

REPO_ROOT = Path(__file__).resolve().parent.parent
TEST_KEY = "test-edinet-key-0000"
TOOL_NAME = "get_edinet_financial_series"

# 検証結果（Issue #432 コメント）の要素ID対応表。
EXPECTED_ELEMENTS = {
    "operating_cash_flow":
        "jppfs_cor:NetCashProvidedByUsedInOperatingActivities",
    "investing_cash_flow":
        "jppfs_cor:NetCashProvidedByUsedInInvestmentActivities",
    "financing_cash_flow":
        "jppfs_cor:NetCashProvidedByUsedInFinancingActivities",
    "capex_tangible":
        "jppfs_cor:PurchaseOfPropertyPlantAndEquipmentInvCF",
    "capex_intangible":
        "jppfs_cor:PurchaseOfIntangibleAssetsInvCF",
    "depreciation_amortization":
        "jppfs_cor:DepreciationAndAmortizationOpeCF",
    "net_sales": "jppfs_cor:NetSales",
    "operating_income": "jppfs_cor:OperatingIncome",
    "profit_attributable_to_owners":
        "jppfs_cor:ProfitLossAttributableToOwnersOfParent",
    "cash_and_cash_equivalents": "jppfs_cor:CashAndCashEquivalents",
    "cash_and_deposits": "jppfs_cor:CashAndDeposits",
    "net_assets": "jppfs_cor:NetAssets",
    "shareholders_equity": "jppfs_cor:ShareholdersEquity",
    "dividends_paid": "jppfs_cor:CashDividendsPaidFinCF",
    "short_term_loans": "jppfs_cor:ShortTermLoansPayable",
    "current_portion_of_long_term_loans":
        "jppfs_cor:CurrentPortionOfLongTermLoansPayable",
    "long_term_loans": "jppfs_cor:LongTermLoansPayable",
    # 実物CSVで確認（2026-12-11）: 1年内償還予定社債の要素IDは
    # CurrentPortionOfBonds（末尾に Payable は付かない）。
    "current_portion_of_bonds": "jppfs_cor:CurrentPortionOfBonds",
    "bonds_payable": "jppfs_cor:BondsPayable",
    # Issue #472: 総資産（貸借対照表の資産合計）。
    "total_assets": "jppfs_cor:Assets",
}

# Issue #472: 経営指標等（jpcrp_cor）の1株当たり項目と発行済
# 株式総数。EPSは連結行（接尾辞なし）／単体行
# （_NonConsolidatedMember）。発行済株式総数と1株配当（#523）は
# 提出会社（単体）の経営指標等の表にだけあるため、連結書類でも
# 常に _NonConsolidatedMember（2026-12-18、7595有報S100YF23で
# 実物確認。連結行は無い）。
# 単位はEPS・配当が JPYPerShares、株式数が shares。
SUMMARY_ELEMENTS = {
    "basic_eps":
        "jpcrp_cor:BasicEarningsLossPerShareSummaryOfBusinessResults",
    "diluted_eps":
        "jpcrp_cor:DilutedEarningsPerShareSummaryOfBusinessResults",
    "issued_shares":
        "jpcrp_cor:TotalNumberOfIssuedSharesSummaryOfBusinessResults",
    # Issue #523: 1株配当（提出会社の経営指標等、基準によらず
    # 同じタグで単体行のみ）。
    "dividend_per_share":
        "jpcrp_cor:DividendPaidPerShareSummaryOfBusinessResults",
    "interim_dividend_per_share":
        "jpcrp_cor:InterimDividendPaidPerShare"
        "SummaryOfBusinessResults",
}
SUMMARY_UNITS = {
    "basic_eps": "JPYPerShares",
    "diluted_eps": "JPYPerShares",
    "issued_shares": "shares",
    "dividend_per_share": "JPYPerShares",
    "interim_dividend_per_share": "JPYPerShares",
}

# 期間（フロー）項目と時点（ストック）項目。
DURATION_ITEMS = [
    "operating_cash_flow", "investing_cash_flow",
    "financing_cash_flow", "capex_tangible", "capex_intangible",
    "depreciation_amortization", "net_sales", "operating_income",
    "profit_attributable_to_owners", "dividends_paid",
]
INSTANT_ITEMS = [
    "cash_and_cash_equivalents", "cash_and_deposits", "net_assets",
    "shareholders_equity", "short_term_loans",
    "current_portion_of_long_term_loans", "long_term_loans",
    "current_portion_of_bonds", "bonds_payable", "total_assets",
]


def _require_financials_module():
    try:
        from app import edinet_financials
    except Exception as e:
        raise AssertionError(
            "app.edinet_financials モジュールがありません"
            f"（実体の置き場所の契約）: {e}")
    for name in ("ensure_financial_schema", "get_cached_series",
                 "request_extraction", "process_pending_jobs"):
        assert hasattr(edinet_financials, name), (
            f"app.edinet_financials に {name} がありません")
    return edinet_financials


def _require_tool_module():
    try:
        from app.core import ai_edinet_financials
    except Exception as e:
        raise AssertionError(
            "app.core.ai_edinet_financials モジュールがありません"
            f"（実体の置き場所の契約）: {e}")
    for name in ("fetch_financial_series", "format_financial_series",
                 "DEFAULT_POLL_TIMEOUT_SECONDS",
                 "DEFAULT_POLL_INTERVAL_SECONDS"):
        assert hasattr(ai_edinet_financials, name), (
            f"app.core.ai_edinet_financials に {name} がありません")
    return ai_edinet_financials


# ------------------------------------------------------------- CSVフィクスチャ

CSV_HEADER = ["要素ID", "項目名", "コンテキストID", "相対年度",
              "連結・個別", "期間・時点", "ユニットID", "単位", "値"]


def _csv_row(element, context, value, *, basis="連結",
             relative="当期", kind="期間", unit="JPY"):
    return [element, "項目", context, relative, basis, kind,
            unit, "円" if unit == "JPY" else unit, str(value)]


def _financial_csv_bytes(rows):
    lines = ["\t".join(CSV_HEADER)]
    lines += ["\t".join(row) for row in rows]
    return ("\r\n".join(lines) + "\r\n").encode("utf-16")


def _summary_rows(values, omit, basis, suffix, rel, dur_ctx, inst_ctx):
    """経営指標等（EPS・発行済株式総数・1株配当）のCSV行。

    EPSは書類の連結・単体に従う。発行済株式総数と1株配当は
    提出会社（単体）の表の行だけが実在するため、連結書類でも
    _NonConsolidatedMember で出す（実物の形、#472・#523修正）。
    """
    rows = []
    for key, element in SUMMARY_ELEMENTS.items():
        if key in omit or key not in values:
            continue
        value = values[key]
        if key == "issued_shares":
            context = inst_ctx + "_NonConsolidatedMember"
            row_basis, kind = "個別", "時点"
        elif key in ("dividend_per_share",
                     "interim_dividend_per_share"):
            context = dur_ctx + "_NonConsolidatedMember"
            row_basis, kind = "個別", "期間"
        else:
            context = dur_ctx + suffix
            row_basis, kind = basis, "期間"
        rows.append(_csv_row(
            element, context,
            "－" if value is None else value,
            basis=row_basis, relative=rel, kind=kind,
            unit=SUMMARY_UNITS[key]))
    return rows


def _annual_rows(current, prior=None, *, basis="連結",
                 omit=(), extra_rows=()):
    """有報CSVの行。current／prior は項目キー→円のdict。"""
    suffix = "" if basis == "連結" else "_NonConsolidatedMember"
    rows = []
    for values, rel, dur_ctx, inst_ctx in (
            (current, "当期", "CurrentYearDuration",
             "CurrentYearInstant"),
            (prior or {}, "前期", "Prior1YearDuration",
             "Prior1YearInstant")):
        for key, value in values.items():
            if key in omit or key not in EXPECTED_ELEMENTS:
                continue
            duration = key in DURATION_ITEMS
            rows.append(_csv_row(
                EXPECTED_ELEMENTS[key],
                (dur_ctx if duration else inst_ctx) + suffix,
                "－" if value is None else value,
                basis=basis, relative=rel,
                kind="期間" if duration else "時点"))
        rows += _summary_rows(values, omit, basis, suffix, rel,
                              dur_ctx, inst_ctx)
    rows += list(extra_rows)
    return rows


def _interim_rows(current, prior=None, *, basis="連結", omit=()):
    suffix = "" if basis == "連結" else "_NonConsolidatedMember"
    rows = []
    for values, rel, dur_ctx, inst_ctx in (
            (current, "当中間期", "InterimDuration", "InterimInstant"),
            (prior or {}, "前中間期", "Prior1InterimDuration",
             "Prior1InterimInstant")):
        for key, value in values.items():
            if key in omit or key not in EXPECTED_ELEMENTS:
                continue
            duration = key in DURATION_ITEMS
            rows.append(_csv_row(
                EXPECTED_ELEMENTS[key],
                (dur_ctx if duration else inst_ctx) + suffix,
                "－" if value is None else value,
                basis=basis, relative=rel,
                kind="期間" if duration else "時点"))
        rows += _summary_rows(values, omit, basis, suffix, rel,
                              dur_ctx, inst_ctx)
    return rows


def _zip_bytes(main_csv, *, main_name=None, extra_files=None):
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr(
            main_name or "jpcrp030000-asr-001_E99999-000_"
            "2026-03-31_01_2026-06-25.csv", main_csv)
        archive.writestr(
            "jpaud-aai-cc-001_E99999-000_2026-03-31_01_2026-06-25.csv",
            _financial_csv_bytes([]))
        for name, content in (extra_files or {}).items():
            archive.writestr(name, content)
    return buffer.getvalue()


# 当期の合成値（円）。百万円換算で読み分けられる値にする。
CURRENT_VALUES = {
    "operating_cash_flow": 12_345_000_000,
    "investing_cash_flow": -3_210_000_000,
    "financing_cash_flow": -1_000_000_000,
    "capex_tangible": -2_500_000_000,
    "capex_intangible": -300_000_000,
    "depreciation_amortization": 1_800_000_000,
    "net_sales": 98_765_000_000,
    "operating_income": 7_654_000_000,
    "profit_attributable_to_owners": 5_432_000_000,
    "cash_and_cash_equivalents": 20_000_000_000,
    "cash_and_deposits": 21_000_000_000,
    "net_assets": 60_000_000_000,
    "shareholders_equity": 55_000_000_000,
    "dividends_paid": -1_234_000_000,
    "short_term_loans": 4_000_000_000,
    "current_portion_of_long_term_loans": 1_500_000_000,
    "long_term_loans": 9_000_000_000,
    "current_portion_of_bonds": 2_000_000_000,
    "bonds_payable": 8_000_000_000,
    # Issue #472: 総資産（円）と経営指標（EPSは円、株式数は株）。
    "total_assets": 150_000_000_000,
    "basic_eps": 543.21,
    "diluted_eps": 530.12,
    "issued_shares": 10_000_000,
    # Issue #523: 年間配当（特別配当込み）と中間配当（円）。
    "dividend_per_share": 80.0,
    "interim_dividend_per_share": 30.0,
    # Issue #437の新項目。日本基準期間では行なし（None）。
    "capex_combined": None,
    "interest_bearing_liabilities_current": None,
    "interest_bearing_liabilities_noncurrent": None,
    "lease_liabilities_current": None,
    "lease_liabilities_noncurrent": None,
    # Issue #585の新項目。このフィクスチャでは行を出さないため
    # 行なし（None）。
    "valuation_and_translation_adjustments": None,
    "treasury_shares": None,
    # Issue #941の内訳項目。このフィクスチャでは行を出さないため
    # 行なし（None）。抽出の振る舞いは test_edinet_items_941.py。
    "gross_profit": None,
    "selling_general_administrative_expenses": None,
    "ordinary_income": None,
    "profit_before_tax": None,
    "income_taxes": None,
    "profit_attributable_to_noncontrolling_interests": None,
    "comprehensive_income": None,
    "current_assets": None,
    "current_liabilities": None,
    "inventories": None,
    "trade_receivables": None,
    "trade_payables": None,
    "trade_and_other_receivables": None,
    "trade_and_other_payables": None,
    "property_plant_and_equipment": None,
    "investment_securities": None,
    "noncontrolling_interests": None,
    "retained_earnings": None,
    "retirement_benefit_liability": None,
    "interest_and_dividends_received": None,
    "interest_paid": None,
    "income_taxes_paid": None,
    "treasury_stock_purchase": None,
    "proceeds_from_share_issuance": None,
    # Issue #943の特別損益。このフィクスチャでは行を出さない
    # ため行なし（None）。
    "extraordinary_income": None,
    "extraordinary_loss": None,
}
PRIOR_VALUES = {
    key: (None if value is None else value - 1_000_000_000)
    for key, value in CURRENT_VALUES.items()}
# 1株当たり・株式数は円の項目と同じ差し引きにしない（#472）。
PRIOR_VALUES.update({
    "basic_eps": 443.21, "diluted_eps": 430.12,
    "issued_shares": 9_800_000,
    "dividend_per_share": 70.0,
    "interim_dividend_per_share": 25.0})

# 日本基準期間で行なしになる新項目キー（Issue #437）。
NEW_ITEM_KEYS = [
    "capex_combined", "interest_bearing_liabilities_current",
    "interest_bearing_liabilities_noncurrent",
    "lease_liabilities_current", "lease_liabilities_noncurrent",
    # Issue #585の新項目（このフィクスチャでは行なし）。
    "valuation_and_translation_adjustments", "treasury_shares",
    # Issue #941の内訳項目（このフィクスチャでは行なし）。
    "gross_profit",
    "selling_general_administrative_expenses",
    "ordinary_income",
    "profit_before_tax",
    "income_taxes",
    "profit_attributable_to_noncontrolling_interests",
    "comprehensive_income",
    "current_assets",
    "current_liabilities",
    "inventories",
    "trade_receivables",
    "trade_payables",
    "trade_and_other_receivables",
    "trade_and_other_payables",
    "property_plant_and_equipment",
    "investment_securities",
    "noncontrolling_interests",
    "retained_earnings",
    "retirement_benefit_liability",
    "interest_and_dividends_received",
    "interest_paid",
    "income_taxes_paid",
    "treasury_stock_purchase",
    "proceeds_from_share_issuance",
    # Issue #943の特別損益（このフィクスチャでは行なし）。
    "extraordinary_income", "extraordinary_loss",
]


# ------------------------------------------------------------- 解析用テストDB

def _analysis_test_db_url():
    base = conninfo_to_dict(TEST_DB_URL).get("dbname") or "stock_test"
    return scratch_db_url(f"{base}_analysis")


def _ensure_analysis_test_db():
    base = conninfo_to_dict(TEST_DB_URL).get("dbname") or "stock_test"
    scratch = f"{base}_analysis"
    parts = conninfo_to_dict(TEST_DB_URL)
    parts["dbname"] = "postgres"
    with psycopg.connect(make_conninfo(**parts),
                         autocommit=True) as admin:
        exists = admin.execute(
            "SELECT 1 FROM pg_database WHERE datname = %s",
            (scratch,)).fetchone()
        if not exists:
            admin.execute(f'CREATE DATABASE "{scratch}"')


@pytest.fixture()
def analysis_db():
    """解析用テストDBへの接続（スキーマ適用済み・空の状態）。

    モジュールが無い現行では ensure を通さず、テーブルがあれば
    掃除だけする（赤の理由をテスト本体に残すため）。
    """
    if not DB_AVAILABLE:
        pytest.skip("test database not available (set TEST_DATABASE_URL)")
    _ensure_analysis_test_db()
    conn = psycopg.connect(_analysis_test_db_url(), row_factory=dict_row)
    try:
        from app import edinet_index
        edinet_index.ensure_schema(conn)
        conn.commit()
    except Exception:
        conn.rollback()
    existing = {
        row["table_name"] for row in conn.execute(
            "SELECT table_name FROM information_schema.tables"
            " WHERE table_schema = 'public'").fetchall()
    }
    for table in ("edinet_documents", "edinet_index_progress",
                  "edinet_financial_series",
                  "edinet_financial_extractions",
                  "edinet_financial_jobs",
                  "edinet_issuer_document_rows",
                  "edinet_issuer_documents",
                  "edinet_issuer_document_targets"):
        if table in existing:
            conn.execute(f"TRUNCATE {table} RESTART IDENTITY CASCADE")
    conn.commit()
    yield conn
    conn.close()


def _db_factory():
    return psycopg.connect(_analysis_test_db_url(), row_factory=dict_row)


def _seed_document(conn, doc_id="S100TEST1", **overrides):
    """インデックスへ書類を1件入れる（PR1の列構成）。"""
    from app import edinet_index
    edinet_index.ensure_schema(conn)
    doc = {
        "doc_id": doc_id, "edinet_code": "E99999",
        "sec_code": "99990", "stock_code": "9999",
        "doc_type_code": "120",
        "period_start": date(2025, 4, 1),
        "period_end": date(2026, 3, 31),
        "submit_datetime": datetime(2026, 6, 25, 15, 0),
        "filer_name": "テスト自動車株式会社",
        "doc_description": "有価証券報告書－第100期(2025/04/01－2026/03/31)",
        "parent_doc_id": None, "csv_flag": True, "xbrl_flag": True,
        "legal_status": "1", "withdrawal_status": "0",
    }
    doc.update(overrides)
    columns = list(doc)
    conn.execute(
        f"INSERT INTO edinet_documents({', '.join(columns)})"
        f" VALUES ({', '.join(['%s'] * len(columns))})"
        " ON CONFLICT(doc_id) DO UPDATE SET "
        + ", ".join(f"{c} = EXCLUDED.{c}" for c in columns[1:]),
        [doc[c] for c in columns])
    conn.commit()
    return doc


class _FakeResponse:
    def __init__(self, status_code=200, content=b"",
                 content_type="application/octet-stream"):
        self.status_code = status_code
        self.content = content
        self.headers = {"Content-Type": content_type}

    @property
    def text(self):
        return self.content.decode("utf-8", errors="replace")

    def json(self):
        return json.loads(self.text)


class _FakeDocumentHttp:
    """edinet_financials.httpx の差し替え。doc_idごとの応答を返す。"""

    def __init__(self):
        self.responses = {}   # doc_id -> _FakeResponse | Exception
        self.requests = []    # {"url", "params", "doc_id"}

    def async_client_factory(self):
        fake = self

        class _FakeAsyncClient:
            def __init__(self, **kwargs):
                pass

            async def __aenter__(self):
                return self

            async def __aexit__(self, *exc):
                return False

            async def get(self, url, params=None, headers=None, **kw):
                doc_id = str(url).rstrip("/").rsplit("/", 1)[-1]
                fake.requests.append({
                    "url": str(url), "params": dict(params or {}),
                    "doc_id": doc_id})
                outcome = fake.responses[doc_id]
                if isinstance(outcome, Exception):
                    raise outcome
                return outcome

        return _FakeAsyncClient

    def namespace(self):
        return SimpleNamespace(
            AsyncClient=self.async_client_factory(),
            HTTPError=httpx.HTTPError,
            RequestError=httpx.RequestError,
            TimeoutException=httpx.TimeoutException,
            ConnectError=httpx.ConnectError)


@pytest.fixture()
def financial_env(monkeypatch):
    """httpx と emit_event を差し替え、取得・ログ・sleepを捕捉する。"""
    try:
        from app import edinet_financials
    except Exception:
        edinet_financials = None
    http = _FakeDocumentHttp()
    events = []
    sleeps = []

    async def fake_sleep(seconds):
        sleeps.append(seconds)

    if edinet_financials is not None:
        monkeypatch.setattr(
            edinet_financials, "httpx", http.namespace())
        monkeypatch.setattr(
            edinet_financials, "emit_event",
            lambda event, severity="INFO", **attrs: events.append(
                {"event": event, "severity": severity,
                 "attributes": dict(attrs)}))
    monkeypatch.delenv("EDINET_API_KEY", raising=False)
    monkeypatch.delenv("ANALYSIS_DATABASE_URL", raising=False)
    return SimpleNamespace(http=http, events=events, sleeps=sleeps,
                           sleep=fake_sleep)


def _events(env, name):
    return [e for e in env.events if e["event"] == name]


def _assert_no_key_leak(env, *texts):
    for text in texts:
        assert TEST_KEY not in str(text)
        assert "Subscription-Key" not in str(text)
    for event in env.events:
        assert TEST_KEY not in str(event)
        assert "Subscription-Key" not in str(event)


def _process(module, env, **kwargs):
    kwargs.setdefault("db", _db_factory)
    kwargs.setdefault("api_key", TEST_KEY)
    kwargs.setdefault("interval_seconds", 0)
    kwargs.setdefault("sleep", env.sleep)
    return asyncio.run(module.process_pending_jobs(**kwargs))


def _request_and_process(module, env, conn, stock_code="9999"):
    module.request_extraction(conn, stock_code)
    conn.commit()
    return _process(module, env)


# ------------------------------------------------------------- 純粋関数: 抽出

def test_japanese_element_mapping_by_extraction():
    """日本基準の要素ID→項目キーの対応は抽出の振る舞いで固定する。

    対応表の内部の形（候補タプル化等、Issue #437）は固定しない。
    """
    for key, element in EXPECTED_ELEMENTS.items():
        context = ("CurrentYearDuration" if key in DURATION_ITEMS
                   else "CurrentYearInstant")
        rows = [_csv_row(element, context, 123_000_000)]
        result = parse_financial_csv(_financial_csv_bytes(rows))
        assert result["current"][key] == 123_000_000, key


def test_parse_annual_consolidated_current_and_prior():
    content = _financial_csv_bytes(
        _annual_rows(CURRENT_VALUES, PRIOR_VALUES))
    result = parse_financial_csv(content)
    assert result["accounting_standard"] == "japanese"
    assert result["basis"] == "consolidated"
    assert result["current"] == CURRENT_VALUES
    assert result["prior"] == PRIOR_VALUES
    assert sorted(result["absent_items"]) == sorted(NEW_ITEM_KEYS)
    assert sorted(result["prior_absent_items"]) == \
        sorted(NEW_ITEM_KEYS)


def test_parse_interim_contexts():
    content = _financial_csv_bytes(
        _interim_rows(CURRENT_VALUES, PRIOR_VALUES))
    result = parse_financial_csv(content)
    assert result["basis"] == "consolidated"
    assert result["current"]["operating_cash_flow"] == \
        CURRENT_VALUES["operating_cash_flow"]
    assert result["prior"]["operating_cash_flow"] == \
        PRIOR_VALUES["operating_cash_flow"]
    assert result["current"]["net_assets"] == \
        CURRENT_VALUES["net_assets"]


def test_parse_interim_ignores_prior_year_end_rows():
    """半期CSVの前期末（Prior1YearInstant）行を前中間期と混ぜない。

    実物の半期報告書では、貸借対照表の比較列は前期末
    （Prior1YearInstant）、キャッシュ・フロー計算書の比較列は
    前中間期末（Prior1InterimInstant）で、現金及び現金同等物は
    両方の行を持つ。どちらも「prior」に潰すと値の食い違う重複
    として失敗する（Issue #432 本番確認で発生）。前中間期は
    Prior1Interim 系だけから取り、前期末の行は使わない。
    """
    rows = _interim_rows(CURRENT_VALUES, PRIOR_VALUES)
    rows += [
        _csv_row(EXPECTED_ELEMENTS["cash_and_cash_equivalents"],
                 "Prior1YearInstant",
                 PRIOR_VALUES["cash_and_cash_equivalents"] + 7_000_000_000,
                 relative="前期末", kind="時点"),
        _csv_row(EXPECTED_ELEMENTS["net_assets"],
                 "Prior1YearInstant",
                 PRIOR_VALUES["net_assets"] + 7_000_000_000,
                 relative="前期末", kind="時点"),
        _csv_row(EXPECTED_ELEMENTS["net_sales"],
                 "Prior1YearDuration",
                 PRIOR_VALUES["net_sales"] + 7_000_000_000,
                 relative="前期", kind="期間"),
    ]
    result = parse_financial_csv(_financial_csv_bytes(rows))
    assert result["current"] == CURRENT_VALUES
    assert result["prior"] == PRIOR_VALUES


def test_parse_interim_prior_absent_without_prior_interim_rows():
    """前中間期の行が無い項目は、前期末の値で埋めず行なしにする。"""
    prior = {key: value for key, value in PRIOR_VALUES.items()
             if key != "net_assets"}
    rows = _interim_rows(CURRENT_VALUES, prior)
    rows.append(_csv_row(
        EXPECTED_ELEMENTS["net_assets"], "Prior1YearInstant",
        PRIOR_VALUES["net_assets"], relative="前期末", kind="時点"))
    result = parse_financial_csv(_financial_csv_bytes(rows))
    assert result["prior"]["net_assets"] is None
    assert "net_assets" in result["prior_absent_items"]


def test_parse_annual_ignores_prior_interim_rows():
    """有報CSVに前中間期の行があっても前期（Prior1Year系）と混ぜない。"""
    rows = _annual_rows(CURRENT_VALUES, PRIOR_VALUES)
    rows.append(_csv_row(
        EXPECTED_ELEMENTS["cash_and_cash_equivalents"],
        "Prior1InterimInstant",
        PRIOR_VALUES["cash_and_cash_equivalents"] + 7_000_000_000,
        relative="前中間期末", kind="時点"))
    result = parse_financial_csv(_financial_csv_bytes(rows))
    assert result["current"] == CURRENT_VALUES
    assert result["prior"] == PRIOR_VALUES


def test_parse_mixed_current_context_families_rejected():
    """当期と当中間期の行が混在するCSVは、どちらか決められず失敗する。"""
    rows = _annual_rows(CURRENT_VALUES)
    rows += _interim_rows(CURRENT_VALUES)
    with pytest.raises(ValueError) as excinfo:
        parse_financial_csv(_financial_csv_bytes(rows))
    assert str(excinfo.value)


def test_parse_non_consolidated_only():
    content = _financial_csv_bytes(_annual_rows(
        CURRENT_VALUES, PRIOR_VALUES, basis="個別"))
    result = parse_financial_csv(content)
    assert result["basis"] == "non_consolidated"
    assert result["current"] == CURRENT_VALUES


def test_parse_prefers_consolidated_and_does_not_mix():
    # 連結には売上高が無く単体にだけある場合も、混ぜずに行なしとする。
    rows = _annual_rows(CURRENT_VALUES, omit=("net_sales",))
    rows += _annual_rows(
        {**CURRENT_VALUES, "net_sales": 1_000_000}, basis="個別")
    result = parse_financial_csv(_financial_csv_bytes(rows))
    assert result["basis"] == "consolidated"
    assert result["current"]["net_sales"] is None
    assert "net_sales" in result["absent_items"]
    assert result["current"]["operating_income"] == \
        CURRENT_VALUES["operating_income"]


def test_parse_excludes_segment_rows():
    segment = _csv_row(
        EXPECTED_ELEMENTS["net_sales"],
        "CurrentYearDuration_AutomobileSegmentMember", 999_000_000)
    rows = _annual_rows(CURRENT_VALUES, extra_rows=[segment])
    result = parse_financial_csv(_financial_csv_bytes(rows))
    assert result["current"]["net_sales"] == \
        CURRENT_VALUES["net_sales"]


def test_parse_dedupes_identical_rows():
    rows = _annual_rows(CURRENT_VALUES)
    rows.append(_csv_row(
        EXPECTED_ELEMENTS["net_sales"], "CurrentYearDuration",
        CURRENT_VALUES["net_sales"]))
    result = parse_financial_csv(_financial_csv_bytes(rows))
    assert result["current"]["net_sales"] == \
        CURRENT_VALUES["net_sales"]


def test_parse_conflicting_duplicate_rows_rejected():
    rows = _annual_rows(CURRENT_VALUES)
    rows.append(_csv_row(
        EXPECTED_ELEMENTS["net_sales"], "CurrentYearDuration",
        CURRENT_VALUES["net_sales"] + 1_000_000))
    with pytest.raises(ValueError) as excinfo:
        parse_financial_csv(_financial_csv_bytes(rows))
    assert str(excinfo.value)


def test_parse_dash_value_is_none_but_row_present():
    values = {**CURRENT_VALUES, "bonds_payable": None}
    result = parse_financial_csv(
        _financial_csv_bytes(_annual_rows(values)))
    assert result["current"]["bonds_payable"] is None
    assert "bonds_payable" not in result["absent_items"]


def test_parse_absent_debt_rows_are_absent_items():
    """無借金企業では有利子負債の行自体が無い。「行なし」として
    取得失敗や0と区別できる形で返す。"""
    debt = ("short_term_loans", "current_portion_of_long_term_loans",
            "long_term_loans", "current_portion_of_bonds",
            "bonds_payable")
    result = parse_financial_csv(_financial_csv_bytes(
        _annual_rows(CURRENT_VALUES, omit=debt)))
    for key in debt:
        assert result["current"][key] is None
        assert key in result["absent_items"]
    assert result["current"]["net_sales"] == \
        CURRENT_VALUES["net_sales"]


def test_parse_ignores_non_jpy_rows():
    rows = _annual_rows(CURRENT_VALUES, omit=("net_sales",))
    rows.append(_csv_row(
        EXPECTED_ELEMENTS["net_sales"], "CurrentYearDuration",
        500_000, unit="USD"))
    result = parse_financial_csv(_financial_csv_bytes(rows))
    assert result["current"]["net_sales"] is None
    assert "net_sales" in result["absent_items"]


def test_parse_ifrs_only():
    """Issue #437: IFRSタグだけのCSVからも値を抽出する。"""
    rows = [
        _csv_row("jpigp_cor:RevenueIFRS", "CurrentYearDuration",
                 98_765_000_000),
        _csv_row(
            "jpigp_cor:NetCashProvidedByUsedInOperatingActivitiesIFRS",
            "CurrentYearDuration", 12_345_000_000),
    ]
    result = parse_financial_csv(_financial_csv_bytes(rows))
    assert result["accounting_standard"] == "ifrs"
    assert result["basis"] == "consolidated"
    assert result["current"]["net_sales"] == 98_765_000_000
    assert result["current"]["operating_cash_flow"] == 12_345_000_000


def test_parse_unknown_when_no_target_rows():
    rows = [_csv_row("jpcrp_cor:SomethingElse",
                     "CurrentYearDuration", 1)]
    result = parse_financial_csv(_financial_csv_bytes(rows))
    assert result["accounting_standard"] == "unknown"


@pytest.mark.parametrize("content", [
    b"not a csv",
    "要素ID\t値\r\nx\t1\r\n".encode("utf-16"),      # 列が足りない
    _financial_csv_bytes([_csv_row(
        EXPECTED_ELEMENTS["net_sales"], "CurrentYearDuration",
        "数値でない")]),
])
def test_parse_rejects_malformed(content):
    with pytest.raises(ValueError) as excinfo:
        parse_financial_csv(content)
    assert str(excinfo.value)


def test_extract_main_csv_from_zip():
    main_csv = _financial_csv_bytes(_annual_rows(CURRENT_VALUES))
    assert extract_main_csv(_zip_bytes(main_csv)) == main_csv


def test_extract_main_csv_falls_back_to_largest_csv():
    main_csv = _financial_csv_bytes(_annual_rows(CURRENT_VALUES))
    archive = _zip_bytes(
        main_csv, main_name="honbun.csv",
        extra_files={"small.csv": _financial_csv_bytes([])})
    assert extract_main_csv(archive) == main_csv


def test_extract_main_csv_rejects_non_zip():
    with pytest.raises(ValueError):
        extract_main_csv(b"not a zip")


def test_extract_main_csv_without_csv_rejected():
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr("readme.txt", "hello")
    with pytest.raises(ValueError) as excinfo:
        extract_main_csv(buffer.getvalue())
    assert str(excinfo.value)


# ------------------------------------------------------------- 純粋関数: 書類選択

def _doc_dict(doc_id, **overrides):
    doc = {
        "doc_id": doc_id, "edinet_code": "E99999",
        "sec_code": "99990", "stock_code": "9999",
        "doc_type_code": "120",
        "period_start": date(2025, 4, 1),
        "period_end": date(2026, 3, 31),
        "submit_datetime": datetime(2026, 6, 25, 15, 0),
        "filer_name": "テスト自動車株式会社",
        "doc_description": "有価証券報告書",
        "parent_doc_id": None, "csv_flag": True, "xbrl_flag": True,
        "legal_status": "1", "withdrawal_status": "0",
    }
    doc.update(overrides)
    return doc


def test_select_annual_latest_correction_wins_with_fallback():
    original = _doc_dict("S100ORIG")
    correction = _doc_dict(
        "S100CORR", doc_type_code="130", parent_doc_id="S100ORIG",
        submit_datetime=datetime(2026, 8, 1, 15, 0),
        doc_description="有価証券報告書の訂正報告書")
    selected = select_target_documents([original, correction])
    assert len(selected["annual"]) == 1
    assert selected["annual"][0]["document"]["doc_id"] == "S100CORR"
    assert [d["doc_id"] for d in
            selected["annual"][0]["fallback_documents"]] == ["S100ORIG"]
    assert selected["interim"] is None


def test_select_excludes_withdrawn_expired_and_no_csv():
    docs = [
        _doc_dict("S100WITH", withdrawal_status="1"),
        _doc_dict("S100EXPI", legal_status="0",
                  period_end=date(2025, 3, 31),
                  period_start=date(2024, 4, 1)),
        _doc_dict("S100NOCS", csv_flag=False,
                  period_end=date(2024, 3, 31),
                  period_start=date(2023, 4, 1)),
        _doc_dict("S100OKOK", period_end=date(2023, 3, 31),
                  period_start=date(2022, 4, 1)),
        _doc_dict("S100OTHR", doc_type_code="180"),
    ]
    selected = select_target_documents(docs)
    assert [e["document"]["doc_id"] for e in selected["annual"]] == \
        ["S100OKOK"]


def test_select_annual_capped_at_ten_documents_newest_first():
    docs = []
    for year in range(2015, 2027):
        docs.append(_doc_dict(
            f"S100Y{year}",
            period_start=date(year - 1, 4, 1),
            period_end=date(year, 3, 31),
            submit_datetime=datetime(year, 6, 25, 15, 0)))
    selected = select_target_documents(docs)
    ends = [e["document"]["period_end"] for e in selected["annual"]]
    assert len(ends) == 10
    assert ends[0] == date(2026, 3, 31)
    assert ends[-1] == date(2017, 3, 31)
    assert ends == sorted(ends, reverse=True)


def test_select_interim_only_after_latest_annual():
    annual = _doc_dict("S100ANN")
    old_interim = _doc_dict(
        "S100OLDI", doc_type_code="160",
        period_start=date(2025, 4, 1), period_end=date(2025, 9, 30),
        submit_datetime=datetime(2025, 11, 13, 15, 0))
    selected = select_target_documents([annual, old_interim])
    assert selected["interim"] is None
    new_interim = _doc_dict(
        "S100NEWI", doc_type_code="160",
        period_start=date(2026, 4, 1), period_end=date(2026, 9, 30),
        submit_datetime=datetime(2026, 11, 13, 15, 0))
    correction = _doc_dict(
        "S100NEWC", doc_type_code="170", parent_doc_id="S100NEWI",
        period_start=date(2026, 4, 1), period_end=date(2026, 9, 30),
        submit_datetime=datetime(2026, 12, 1, 15, 0))
    selected = select_target_documents(
        [annual, old_interim, new_interim, correction])
    assert selected["interim"]["document"]["doc_id"] == "S100NEWC"
    assert [d["doc_id"] for d in
            selected["interim"]["fallback_documents"]] == ["S100NEWI"]


# ------------------------------------------------------------- スキーマとジョブ表

def test_ensure_schema_creates_financial_tables(analysis_db):
    module = _require_financials_module()
    module.ensure_financial_schema(analysis_db)
    module.ensure_financial_schema(analysis_db)  # 冪等
    analysis_db.commit()
    tables = {
        row["table_name"] for row in analysis_db.execute(
            "SELECT table_name FROM information_schema.tables"
            " WHERE table_schema = 'public'").fetchall()
    }
    assert {"edinet_financial_series", "edinet_financial_extractions",
            "edinet_financial_jobs"} <= tables


def test_edinet_index_ensure_schema_also_creates_financial_tables(
        analysis_db):
    _require_financials_module()
    from app import edinet_index
    for table in ("edinet_financial_series",
                  "edinet_financial_extractions",
                  "edinet_financial_jobs"):
        analysis_db.execute(f"DROP TABLE IF EXISTS {table} CASCADE")
    analysis_db.commit()
    edinet_index.ensure_schema(analysis_db)
    analysis_db.commit()
    tables = {
        row["table_name"] for row in analysis_db.execute(
            "SELECT table_name FROM information_schema.tables"
            " WHERE table_schema = 'public'").fetchall()
    }
    assert {"edinet_financial_series", "edinet_financial_extractions",
            "edinet_financial_jobs"} <= tables


def test_request_extraction_is_idempotent_while_pending(analysis_db):
    module = _require_financials_module()
    module.ensure_financial_schema(analysis_db)
    first = module.request_extraction(analysis_db, "9999")
    second = module.request_extraction(analysis_db, "99990")
    analysis_db.commit()
    assert first["status"] == "pending"
    assert second["id"] == first["id"]
    count = analysis_db.execute(
        "SELECT count(*) AS n FROM edinet_financial_jobs"
        " WHERE stock_code = '9999'").fetchone()["n"]
    assert count == 1


def test_get_cached_series_missing_without_cache(analysis_db):
    module = _require_financials_module()
    module.ensure_financial_schema(analysis_db)
    _seed_document(analysis_db)
    result = module.get_cached_series(analysis_db, "9999")
    assert result["status"] == "missing"
    assert result["annual"] == []
    assert result["interim"] is None


# ------------------------------------------------------------- ジョブ処理

def _seed_annual_with_csv(env, conn, doc_id="S100TEST1",
                          current=None, prior=None, **doc_overrides):
    _seed_document(conn, doc_id, **doc_overrides)
    env.http.responses[doc_id] = _FakeResponse(content=_zip_bytes(
        _financial_csv_bytes(_annual_rows(
            current or CURRENT_VALUES,
            PRIOR_VALUES if prior is None else prior))))


def test_process_job_extracts_and_caches_series(
        analysis_db, financial_env):
    module = _require_financials_module()
    _seed_annual_with_csv(financial_env, analysis_db)
    summary = _request_and_process(module, financial_env, analysis_db)
    assert summary["status"] == "ok"
    assert summary["processed"] == 1
    assert summary["succeeded"] == 1
    assert summary["failed"] == 0
    # 書類取得APIへ type=5 で取得する。
    request = financial_env.http.requests[0]
    assert request["url"].endswith("/documents/S100TEST1")
    assert request["params"]["type"] == "5"
    assert request["params"]["Subscription-Key"] == TEST_KEY
    result = module.get_cached_series(analysis_db, "9999")
    assert result["status"] == "ok"
    # 当期＋前期の2年分。円で保持する。
    assert [p["period_end"] for p in result["annual"]] == [
        date(2025, 3, 31), date(2026, 3, 31)]
    assert result["annual"][0]["period_start"] == date(2024, 4, 1)
    assert result["annual"][1]["period_start"] == date(2025, 4, 1)
    assert result["annual"][1]["values"] == CURRENT_VALUES
    assert result["annual"][0]["values"] == PRIOR_VALUES
    assert result["annual"][1]["basis"] == "consolidated"
    source = result["annual"][1]["source"]
    assert source["doc_id"] == "S100TEST1"
    assert "有価証券報告書" in source["doc_description"]
    assert source["submit_datetime"] is not None
    assert result["job"]["status"] == "done"
    finished = _events(financial_env, "edinet_financials.job_finished")
    assert finished and finished[0]["attributes"]["stock_code"] == "9999"
    assert finished[0]["attributes"]["status"] == "ok"
    _assert_no_key_leak(financial_env, summary, result)


def test_process_job_ten_year_series_with_prior_years(
        analysis_db, financial_env):
    module = _require_financials_module()
    for year in range(2018, 2027):
        values = {**CURRENT_VALUES,
                  "net_sales": year * 1_000_000_000}
        prior = {**CURRENT_VALUES,
                 "net_sales": (year - 1) * 1_000_000_000}
        _seed_annual_with_csv(
            financial_env, analysis_db, doc_id=f"S100Y{year}",
            current=values, prior=prior,
            period_start=date(year - 1, 4, 1),
            period_end=date(year, 3, 31),
            submit_datetime=datetime(year, 6, 25, 15, 0))
    summary = _request_and_process(module, financial_env, analysis_db)
    assert summary["status"] == "ok"
    result = module.get_cached_series(analysis_db, "9999")
    ends = [p["period_end"] for p in result["annual"]]
    assert len(ends) == 10
    assert ends[0] == date(2017, 3, 31)
    assert ends[-1] == date(2026, 3, 31)
    # 同一期末ではその期の書類の当期が、前年の書類の前期より優先する。
    sales = [p["values"]["net_sales"] for p in result["annual"]]
    assert sales == [year * 1_000_000_000
                     for year in range(2017, 2027)]


def test_process_job_includes_latest_interim(
        analysis_db, financial_env):
    module = _require_financials_module()
    _seed_annual_with_csv(financial_env, analysis_db)
    _seed_document(
        analysis_db, "S100INTE", doc_type_code="160",
        period_start=date(2026, 4, 1), period_end=date(2026, 9, 30),
        submit_datetime=datetime(2026, 11, 13, 15, 0),
        doc_description="半期報告書－第101期中(2026/04/01－2026/09/30)")
    interim_values = {**CURRENT_VALUES,
                      "operating_cash_flow": -1_026_000_000}
    financial_env.http.responses["S100INTE"] = _FakeResponse(
        content=_zip_bytes(_financial_csv_bytes(
            _interim_rows(interim_values, PRIOR_VALUES))))
    summary = _request_and_process(module, financial_env, analysis_db)
    assert summary["status"] == "ok"
    result = module.get_cached_series(analysis_db, "9999")
    assert result["interim"]["period_end"] == date(2026, 9, 30)
    assert result["interim"]["period_start"] == date(2026, 4, 1)
    assert result["interim"]["values"]["operating_cash_flow"] == \
        -1_026_000_000
    assert "半期報告書" in \
        result["interim"]["source"]["doc_description"]


def test_process_job_correction_fills_missing_from_parent(
        analysis_db, financial_env):
    module = _require_financials_module()
    _seed_annual_with_csv(financial_env, analysis_db, doc_id="S100ORIG")
    _seed_document(
        analysis_db, "S100CORR", doc_type_code="130",
        parent_doc_id="S100ORIG",
        submit_datetime=datetime(2026, 8, 1, 15, 0),
        doc_description="有価証券報告書の訂正報告書")
    # 訂正書類には売上高の訂正だけが載っている。
    corrected = {"net_sales": 99_999_000_000}
    financial_env.http.responses["S100CORR"] = _FakeResponse(
        content=_zip_bytes(_financial_csv_bytes(
            _annual_rows(corrected))))
    summary = _request_and_process(module, financial_env, analysis_db)
    assert summary["status"] == "ok"
    result = module.get_cached_series(analysis_db, "9999")
    latest = result["annual"][-1]
    assert latest["values"]["net_sales"] == 99_999_000_000
    # 訂正に無い項目は親書類の値で補う。
    assert latest["values"]["operating_cash_flow"] == \
        CURRENT_VALUES["operating_cash_flow"]
    assert latest["source"]["doc_id"] == "S100CORR"


def test_process_job_non_consolidated_basis_recorded(
        analysis_db, financial_env):
    module = _require_financials_module()
    _seed_document(analysis_db)
    financial_env.http.responses["S100TEST1"] = _FakeResponse(
        content=_zip_bytes(_financial_csv_bytes(_annual_rows(
            CURRENT_VALUES, PRIOR_VALUES, basis="個別"))))
    _request_and_process(module, financial_env, analysis_db)
    result = module.get_cached_series(analysis_db, "9999")
    assert result["status"] == "ok"
    assert all(p["basis"] == "non_consolidated"
               for p in result["annual"])


def test_process_job_ifrs_series_is_cached(
        analysis_db, financial_env):
    """Issue #437: IFRS企業も系列を抽出して ok で確定する。"""
    module = _require_financials_module()
    _seed_document(analysis_db)
    rows = [_csv_row("jpigp_cor:RevenueIFRS",
                     "CurrentYearDuration", 98_765_000_000)]
    financial_env.http.responses["S100TEST1"] = _FakeResponse(
        content=_zip_bytes(_financial_csv_bytes(rows)))
    summary = _request_and_process(module, financial_env, analysis_db)
    assert summary["status"] == "ok"
    result = module.get_cached_series(analysis_db, "9999")
    assert result["status"] == "ok"
    assert result["annual"][-1]["accounting_standard"] == "ifrs"
    assert result["annual"][-1]["values"]["net_sales"] == \
        98_765_000_000
    assert result["job"]["status"] == "done"


def test_process_job_interim_ifrs_shows_only_ifrs_periods(
        analysis_db, financial_env):
    """Issue #437: 中間期でIFRSへ移行したら、移行前の日本基準の
    年度期間は欠損として出さず、IFRSの中間期だけを返す。"""
    module = _require_financials_module()
    _seed_annual_with_csv(financial_env, analysis_db)
    _seed_document(
        analysis_db, "S100INTE", doc_type_code="160",
        period_start=date(2026, 4, 1), period_end=date(2026, 9, 30),
        submit_datetime=datetime(2026, 11, 13, 15, 0),
        doc_description="半期報告書－第101期中(2026/04/01－2026/09/30)")
    rows = [_csv_row("jpigp_cor:RevenueIFRS",
                     "InterimDuration", 50_000_000_000)]
    financial_env.http.responses["S100INTE"] = _FakeResponse(
        content=_zip_bytes(_financial_csv_bytes(rows)))
    summary = _request_and_process(module, financial_env, analysis_db)
    assert summary["status"] == "ok"
    result = module.get_cached_series(analysis_db, "9999")
    assert result["status"] == "ok"
    assert result["annual"] == []
    assert result["interim"]["accounting_standard"] == "ifrs"
    assert result["interim"]["values"]["net_sales"] == 50_000_000_000
    assert result["job"]["status"] == "done"


def test_process_job_no_documents(analysis_db, financial_env):
    module = _require_financials_module()
    module.ensure_financial_schema(analysis_db)
    summary = _request_and_process(module, financial_env, analysis_db)
    assert summary["status"] == "ok"
    assert financial_env.http.requests == []
    result = module.get_cached_series(analysis_db, "9999")
    assert result["status"] == "no_documents"
    assert result["reason"]
    assert result["job"]["status"] == "done"


def test_process_job_fetch_failure_marks_job_failed(
        analysis_db, financial_env):
    module = _require_financials_module()
    _seed_document(analysis_db)
    financial_env.http.responses["S100TEST1"] = _FakeResponse(
        status_code=429, content=b"Too Many Requests")
    summary = _request_and_process(module, financial_env, analysis_db)
    assert summary["failed"] == 1
    result = module.get_cached_series(analysis_db, "9999")
    assert result["job"]["status"] == "failed"
    assert "429" in result["job"]["reason"]
    failed = _events(financial_env, "edinet_financials.job_failed")
    assert failed and failed[0]["severity"] == "ERROR"
    _assert_no_key_leak(financial_env, summary, result)


def test_process_job_json_error_response_is_failure(
        analysis_db, financial_env):
    """書類取得APIは失敗してもHTTP 200でJSONを返すことがある。"""
    module = _require_financials_module()
    _seed_document(analysis_db)
    financial_env.http.responses["S100TEST1"] = _FakeResponse(
        status_code=200,
        content=json.dumps({"metadata": {"status": "404"}}).encode(),
        content_type="application/json; charset=utf-8")
    summary = _request_and_process(module, financial_env, analysis_db)
    assert summary["failed"] == 1
    result = module.get_cached_series(analysis_db, "9999")
    assert result["job"]["status"] == "failed"
    assert result["job"]["reason"]
    _assert_no_key_leak(financial_env, summary, result)


def test_process_job_connection_error_reason_has_no_key(
        analysis_db, financial_env):
    module = _require_financials_module()
    _seed_document(analysis_db)
    financial_env.http.responses["S100TEST1"] = httpx.ConnectError(
        "failed https://api.edinet-fsa.go.jp/api/v2/documents/"
        f"S100TEST1?type=5&Subscription-Key={TEST_KEY}")
    summary = _request_and_process(module, financial_env, analysis_db)
    assert summary["failed"] == 1
    result = module.get_cached_series(analysis_db, "9999")
    _assert_no_key_leak(financial_env, summary, result)


def test_process_without_api_key_skips_and_keeps_job(
        analysis_db, financial_env):
    module = _require_financials_module()
    _seed_annual_with_csv(financial_env, analysis_db)
    module.request_extraction(analysis_db, "9999")
    analysis_db.commit()
    summary = _process(module, financial_env, api_key=None)
    assert summary["status"] == "skipped"
    assert "EDINET_API_KEY" in summary["reason"]
    assert financial_env.http.requests == []
    result = module.get_cached_series(analysis_db, "9999")
    assert result["job"]["status"] == "pending"


def test_process_with_no_jobs_is_ok(analysis_db, financial_env):
    module = _require_financials_module()
    module.ensure_financial_schema(analysis_db)
    analysis_db.commit()
    summary = _process(module, financial_env)
    assert summary["status"] == "ok"
    assert summary["processed"] == 0


def test_process_reclaims_stale_running_job(
        analysis_db, financial_env):
    module = _require_financials_module()
    _seed_annual_with_csv(financial_env, analysis_db)
    job = module.request_extraction(analysis_db, "9999")
    analysis_db.execute(
        "UPDATE edinet_financial_jobs SET status = 'running',"
        " updated_at = now() - interval '11 minutes' WHERE id = %s",
        (job["id"],))
    analysis_db.commit()
    summary = _process(module, financial_env)
    assert summary["succeeded"] == 1
    assert module.get_cached_series(
        analysis_db, "9999")["status"] == "ok"


def test_process_skips_when_financial_lock_held(
        analysis_db, financial_env):
    module = _require_financials_module()
    assert FINANCIAL_LOCK_KEY != ADVISORY_LOCK_KEY
    _seed_annual_with_csv(financial_env, analysis_db)
    module.request_extraction(analysis_db, "9999")
    analysis_db.commit()
    analysis_db.execute(
        "SELECT pg_advisory_lock(%s)", (FINANCIAL_LOCK_KEY,))
    try:
        summary = _process(module, financial_env)
    finally:
        analysis_db.execute(
            "SELECT pg_advisory_unlock(%s)",
            (FINANCIAL_LOCK_KEY,))
        analysis_db.commit()
    assert summary["status"] == "skipped"
    assert summary["reason"]
    assert financial_env.http.requests == []


def test_process_runs_while_index_lock_held(
        analysis_db, financial_env):
    """インデックス取得（初期構築・日次差分）とジョブ処理は
    排他を共有せず、互いを止めない。"""
    module = _require_financials_module()
    _seed_annual_with_csv(financial_env, analysis_db)
    module.request_extraction(analysis_db, "9999")
    analysis_db.commit()
    analysis_db.execute(
        "SELECT pg_advisory_lock(%s)", (ADVISORY_LOCK_KEY,))
    try:
        summary = _process(module, financial_env)
    finally:
        analysis_db.execute(
            "SELECT pg_advisory_unlock(%s)",
            (ADVISORY_LOCK_KEY,))
        analysis_db.commit()
    assert summary["succeeded"] == 1


def test_cached_series_becomes_stale_when_new_document_indexed(
        analysis_db, financial_env):
    module = _require_financials_module()
    _seed_annual_with_csv(financial_env, analysis_db)
    _request_and_process(module, financial_env, analysis_db)
    assert module.get_cached_series(
        analysis_db, "9999")["status"] == "ok"
    # 新しい有報がインデックスに入るとキャッシュは古くなる。
    _seed_document(
        analysis_db, "S100NEXT",
        period_start=date(2026, 4, 1), period_end=date(2027, 3, 31),
        submit_datetime=datetime(2027, 6, 25, 15, 0))
    result = module.get_cached_series(analysis_db, "9999")
    assert result["status"] == "stale"
    assert result["annual"]  # 古いキャッシュは併せて返す


def test_request_after_failure_requeues(analysis_db, financial_env):
    module = _require_financials_module()
    _seed_document(analysis_db)
    financial_env.http.responses["S100TEST1"] = _FakeResponse(
        status_code=500, content=b"error")
    _request_and_process(module, financial_env, analysis_db)
    assert module.get_cached_series(
        analysis_db, "9999")["job"]["status"] == "failed"
    job = module.request_extraction(analysis_db, "9999")
    analysis_db.commit()
    assert job["status"] == "pending"


# ------------------------------------------------------------- 整形（純粋関数）

def _series_result(**overrides):
    result = {
        "status": "ok", "reason": None, "stock_code": "9999",
        "annual": [{
            "period_start": date(2025, 4, 1),
            "period_end": date(2026, 3, 31),
            "basis": "consolidated", "accounting_standard": "japanese",
            "values": dict(CURRENT_VALUES),
            "absent_items": [],
            "source": {
                "doc_id": "S100TEST1",
                "doc_description":
                    "有価証券報告書－第100期(2025/04/01－2026/03/31)",
                "submit_datetime": datetime(2026, 6, 25, 15, 0),
            },
        }],
        "interim": None, "job": None,
    }
    result.update(overrides)
    return result


def test_format_series_millions_unit_and_source():
    tool = _require_tool_module()
    text = tool.format_financial_series(_series_result())
    assert "9999" in text
    assert "百万円" in text
    assert "連結" in text
    # 円→百万円。営業CF 12,345百万円、売上高 98,765百万円。
    assert "12,345" in text
    assert "98,765" in text
    assert "-3,210" in text
    for label in ("営業CF", "投資CF", "財務CF", "設備投資",
                  "減価償却費", "売上高", "営業利益", "純利益",
                  "現金及び現金同等物", "現金及び預金", "純資産",
                  "株主資本", "配当金支払額", "有利子負債",
                  "短期借入金", "長期借入金", "社債"):
        assert label in text, label
    # 出典: EDINET・書類名・提出日・対象期間。
    assert "EDINET" in text
    assert "有価証券報告書" in text
    assert "2026-06-25" in text
    assert "2025-04-01" in text and "2026-03-31" in text


def test_format_series_non_consolidated_is_explicit():
    tool = _require_tool_module()
    result = _series_result()
    result["annual"][0]["basis"] = "non_consolidated"
    text = tool.format_financial_series(result)
    assert "単体" in text


def test_format_series_absent_debt_is_row_absent_not_zero():
    tool = _require_tool_module()
    result = _series_result()
    debt = ("short_term_loans", "current_portion_of_long_term_loans",
            "long_term_loans", "current_portion_of_bonds",
            "bonds_payable")
    for key in debt:
        result["annual"][0]["values"][key] = None
    result["annual"][0]["absent_items"] = list(debt)
    text = tool.format_financial_series(result)
    assert "行なし" in text


def test_format_series_dash_value_shown_as_dash():
    tool = _require_tool_module()
    result = _series_result()
    result["annual"][0]["values"]["bonds_payable"] = None
    text = tool.format_financial_series(result)
    assert "－" in text
    assert "行なし" not in text


def test_format_series_includes_interim_section():
    tool = _require_tool_module()
    result = _series_result(interim={
        "period_start": date(2026, 4, 1),
        "period_end": date(2026, 9, 30),
        "basis": "consolidated", "accounting_standard": "japanese",
        "values": {**CURRENT_VALUES,
                   "operating_cash_flow": -1_026_000_000},
        "absent_items": [],
        "source": {
            "doc_id": "S100INTE",
            "doc_description": "半期報告書－第101期中",
            "submit_datetime": datetime(2026, 11, 13, 15, 0),
        },
    })
    text = tool.format_financial_series(result)
    assert "中間期" in text
    assert "-1,026" in text
    assert "半期報告書" in text
    assert "2026-11-13" in text


# ------------------------------------------------------------- ツール入口（ポーリング）

class _FakeClock:
    def __init__(self):
        self.now = 0.0
        self.sleeps = []

    def monotonic(self):
        return self.now

    def sleep(self, seconds):
        self.sleeps.append(seconds)
        self.now += seconds


def _fetch(tool, clock, **kwargs):
    kwargs.setdefault("db", _db_factory)
    kwargs.setdefault("timeout_seconds", 10)
    kwargs.setdefault("poll_interval_seconds", 1)
    kwargs.setdefault("sleep", clock.sleep)
    kwargs.setdefault("monotonic", clock.monotonic)
    return tool.fetch_financial_series(
        kwargs.pop("stock_code", "9999"), **kwargs)


def test_fetch_returns_cached_series_without_job(
        analysis_db, financial_env):
    module = _require_financials_module()
    tool = _require_tool_module()
    _seed_annual_with_csv(financial_env, analysis_db)
    _request_and_process(module, financial_env, analysis_db)
    clock = _FakeClock()
    result = _fetch(tool, clock)
    assert result["status"] == "ok"
    assert "12,345" in result["text"]
    assert clock.sleeps == []  # キャッシュがあれば待たない


def test_fetch_requests_job_and_polls_until_ready(
        analysis_db, financial_env):
    module = _require_financials_module()
    tool = _require_tool_module()
    _seed_annual_with_csv(financial_env, analysis_db)
    clock = _FakeClock()
    processed = []

    def sleep_then_process(seconds):
        clock.sleep(seconds)
        if not processed:
            processed.append(True)
            _process(module, financial_env)

    result = _fetch(tool, clock, sleep=sleep_then_process)
    assert result["status"] == "ok"
    assert "12,345" in result["text"]
    assert processed  # 依頼したジョブが処理されてから返る
    assert module.get_cached_series(
        analysis_db, "9999")["job"]["status"] == "done"


def test_fetch_pending_when_not_ready_in_time(
        analysis_db, financial_env):
    _require_financials_module()
    tool = _require_tool_module()
    _seed_document(analysis_db)
    clock = _FakeClock()
    result = _fetch(tool, clock, timeout_seconds=3)
    assert result["status"] == "pending"
    assert "準備中" in result["text"]
    assert "不足" in result["text"]
    assert "推測" in result["text"]
    # 依頼はジョブ表に残り、次回に備える。
    job = analysis_db.execute(
        "SELECT status FROM edinet_financial_jobs"
        " WHERE stock_code = '9999'").fetchone()
    assert job["status"] == "pending"


def test_fetch_stale_cache_returned_with_updating_note(
        analysis_db, financial_env):
    module = _require_financials_module()
    tool = _require_tool_module()
    _seed_annual_with_csv(financial_env, analysis_db)
    _request_and_process(module, financial_env, analysis_db)
    _seed_document(
        analysis_db, "S100NEXT",
        period_start=date(2026, 4, 1), period_end=date(2027, 3, 31),
        submit_datetime=datetime(2027, 6, 25, 15, 0))
    clock = _FakeClock()
    result = _fetch(tool, clock, timeout_seconds=2)
    assert result["status"] == "stale"
    assert "更新中" in result["text"]
    assert "12,345" in result["text"]  # 古いキャッシュも併せて返す


def test_fetch_failed_job_returns_reason(
        analysis_db, financial_env):
    module = _require_financials_module()
    tool = _require_tool_module()
    _seed_document(analysis_db)
    financial_env.http.responses["S100TEST1"] = _FakeResponse(
        status_code=500, content=b"error")
    clock = _FakeClock()

    def sleep_then_process(seconds):
        clock.sleep(seconds)
        _process(module, financial_env)

    result = _fetch(tool, clock, sleep=sleep_then_process)
    assert result["status"] == "failed"
    assert "500" in result["text"]
    assert "不足" in result["text"]
    assert "推測" in result["text"]
    _assert_no_key_leak(financial_env, result)


def test_fetch_ifrs_returns_series(analysis_db, financial_env):
    module = _require_financials_module()
    tool = _require_tool_module()
    _seed_document(analysis_db)
    rows = [_csv_row("jpigp_cor:RevenueIFRS",
                     "CurrentYearDuration", 98_765_000_000)]
    financial_env.http.responses["S100TEST1"] = _FakeResponse(
        content=_zip_bytes(_financial_csv_bytes(rows)))
    _request_and_process(module, financial_env, analysis_db)
    result = _fetch(tool, _FakeClock())
    assert result["status"] == "ok"
    assert "IFRS" in result["text"]
    assert "未対応" not in result["text"]
    assert "98,765" in result["text"]


def test_fetch_no_documents_returns_reason(
        analysis_db, financial_env):
    module = _require_financials_module()
    tool = _require_tool_module()
    module.ensure_financial_schema(analysis_db)
    analysis_db.commit()
    _request_and_process(module, financial_env, analysis_db)
    result = _fetch(tool, _FakeClock())
    assert result["status"] == "no_documents"
    assert "不足" in result["text"]
    assert "推測" in result["text"]


def test_fetch_unavailable_without_analysis_db_url(monkeypatch):
    _require_tool_module()
    tool = _require_tool_module()
    monkeypatch.delenv("ANALYSIS_DATABASE_URL", raising=False)
    result = tool.fetch_financial_series("9999")
    assert result["status"] == "unavailable"
    assert "ANALYSIS_DATABASE_URL" in result["text"]
    assert "不足" in result["text"]


def test_fetch_unavailable_when_db_unreachable(monkeypatch):
    tool = _require_tool_module()
    monkeypatch.setenv(
        "ANALYSIS_DATABASE_URL",
        "postgresql://stock:secret-password@127.0.0.1:1/stock_analysis")
    result = tool.fetch_financial_series("9999")
    assert result["status"] == "unavailable"
    assert "secret-password" not in result["text"]
    assert "postgresql://" not in result["text"]


@pytest.mark.parametrize("code", ["", "  ", "99", "99999x", "あいうえ"])
def test_fetch_invalid_stock_code(code):
    tool = _require_tool_module()
    result = tool.fetch_financial_series(code)
    assert result["status"] == "invalid"
    assert "銘柄コード" in result["text"]


def test_fetch_normalizes_stock_code(analysis_db, financial_env):
    module = _require_financials_module()
    tool = _require_tool_module()
    _seed_annual_with_csv(financial_env, analysis_db)
    _request_and_process(module, financial_env, analysis_db)
    result = _fetch(tool, _FakeClock(), stock_code="99990")
    assert result["status"] == "ok"


# ------------------------------------------------------------- ツール定義・実行・ログ

def test_tool_definition_registered():
    _require_tool_module()
    definitions = {
        d["function"]["name"]: d for d in ai_tools.TOOL_DEFINITIONS}
    assert TOOL_NAME in definitions
    function = definitions[TOOL_NAME]["function"]
    assert function["parameters"]["required"] == ["stock_code"]
    assert set(function["parameters"]["properties"]) == {"stock_code"}
    assert "財務" in function["description"]


def test_tool_not_in_final_phase():
    _require_tool_module()
    names = {d["function"]["name"]
             for d in ai_tools.CALCULATE_TOOL_DEFINITIONS}
    assert TOOL_NAME not in names
    assert names == {"calculate"}


def test_text_tool_call_healing_recognizes_tool():
    _require_tool_module()
    content = (
        f"<tool_call>\n<function={TOOL_NAME}>\n"
        "<parameter=stock_code>\n9999\n</parameter>\n"
        "</function>\n</tool_call>")
    calls = parse_text_tool_calls(content)
    assert calls == [{"name": TOOL_NAME,
                      "arguments": {"stock_code": "9999"}}]


def test_guidance_mentions_tool_and_base_instruction_unchanged():
    _require_tool_module()
    assert TOOL_NAME in ac.TOOL_CARD_GUIDANCE
    assert "銘柄コード" in ac.TOOL_CARD_GUIDANCE
    assert "EDINET" in ac.TOOL_CARD_GUIDANCE
    # OFF時は従来と同一（ベース指示にツールの案内を入れない）。
    assert TOOL_NAME not in ac.BASE_INSTRUCTION


def test_execute_tool_returns_series_and_logs(
        analysis_db, financial_env, monkeypatch):
    module = _require_financials_module()
    _require_tool_module()
    _seed_annual_with_csv(financial_env, analysis_db)
    _request_and_process(module, financial_env, analysis_db)
    monkeypatch.setenv(
        "ANALYSIS_DATABASE_URL", _analysis_test_db_url())
    events = []
    monkeypatch.setattr(
        ai_tools, "emit_event",
        lambda event, severity="INFO", **attrs: events.append(
            {"event": event, "severity": severity,
             "attributes": dict(attrs)}))
    text = ai_tools.execute_tool(
        TOOL_NAME, {"stock_code": "9999"}, consultation_id=42)
    assert "12,345" in text
    assert "EDINET" in text
    logged = [e for e in events
              if e["event"] == f"ai_tool.{TOOL_NAME}"]
    assert logged and logged[0]["attributes"]["success"] is True
    assert logged[0]["attributes"]["consultation_id"] == 42
    assert logged[0]["attributes"]["stock_code"] == "9999"
    assert logged[0]["attributes"]["status"] == "ok"
    assert logged[0]["attributes"]["result_chars"] == len(text)


def test_execute_tool_failure_logs_error(monkeypatch):
    _require_tool_module()
    monkeypatch.delenv("ANALYSIS_DATABASE_URL", raising=False)
    events = []
    monkeypatch.setattr(
        ai_tools, "emit_event",
        lambda event, severity="INFO", **attrs: events.append(
            {"event": event, "severity": severity,
             "attributes": dict(attrs)}))
    text = ai_tools.execute_tool(
        TOOL_NAME, {"stock_code": "9999"}, consultation_id=42)
    assert "不足" in text  # 相談は失敗にせず文字列で返す
    logged = [e for e in events
              if e["event"] == f"ai_tool.{TOOL_NAME}"]
    assert logged and logged[0]["severity"] == "ERROR"
    assert logged[0]["attributes"]["success"] is False
    assert logged[0]["attributes"]["reason"]


# ------------------------------------------------------------- 常駐ループとの並行

def test_serve_processes_jobs_while_waiting(
        analysis_db, financial_env, monkeypatch):
    """初期構築・日次差分の待ち時間にもジョブを処理し、
    待ちの途中で依頼された抽出が完了する。"""
    module = _require_financials_module()
    from app import edinet_index
    from app.config import JST
    _seed_annual_with_csv(financial_env, analysis_db)
    # インデックス取得はフェイクHTTP（書類一覧）へ差し替える。
    index_requests = []

    class _IndexResponse:
        status_code = 200

        def json(self):
            return {"metadata": {"status": "200", "message": "OK"},
                    "results": []}

    class _IndexClient:
        def __init__(self, **kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *exc):
            return False

        async def get(self, url, params=None, headers=None, **kw):
            index_requests.append(dict(params or {}))
            return _IndexResponse()

    monkeypatch.setattr(
        edinet_index, "httpx", SimpleNamespace(
            AsyncClient=_IndexClient, HTTPError=httpx.HTTPError))
    monkeypatch.setattr(
        edinet_index, "emit_event", lambda *a, **k: None)
    # 進捗を当日まで進めておき、起動時構築を短くする。
    analysis_db.execute(
        "INSERT INTO edinet_index_progress(id, last_fetched_date)"
        " VALUES (1, %s) ON CONFLICT(id) DO UPDATE"
        " SET last_fetched_date = EXCLUDED.last_fetched_date",
        (date(2026, 6, 26),))
    module.request_extraction(analysis_db, "9999")
    analysis_db.commit()
    state = {"now": datetime(2026, 6, 26, 12, 0, tzinfo=JST)}

    async def fake_sleep(seconds):
        state["now"] += timedelta(seconds=seconds)
        await asyncio.sleep(0)

    async def fake_job_sleep(seconds):
        await asyncio.sleep(0)

    asyncio.run(edinet_index.serve(
        db=_db_factory, api_key=TEST_KEY, interval_seconds=0,
        sleep=fake_sleep, now_fn=lambda: state["now"], max_cycles=1,
        job_poll_seconds=1, job_sleep=fake_job_sleep))
    result = module.get_cached_series(analysis_db, "9999")
    assert result["status"] == "ok"
    assert result["job"]["status"] == "done"


def _run_job_loop(monkeypatch, outcomes):
    """_job_loop を outcomes の件数だけ回してイベントを集める。"""
    from app import edinet_financials, edinet_index
    events = []
    monkeypatch.setattr(
        edinet_index, "emit_event",
        lambda event, severity="INFO", **attrs: events.append(
            {"event": event, "severity": severity,
             "attributes": dict(attrs)}))
    remaining = list(outcomes)

    async def fake_process(**kwargs):
        outcome = remaining.pop(0)
        if isinstance(outcome, Exception):
            raise outcome
        return outcome

    monkeypatch.setattr(
        edinet_financials, "process_pending_jobs", fake_process)
    sleeps = {"count": 0}

    async def fake_job_sleep(seconds):
        sleeps["count"] += 1
        if sleeps["count"] >= len(outcomes):
            raise asyncio.CancelledError

    async def no_sleep(seconds):
        return None

    with pytest.raises(asyncio.CancelledError):
        asyncio.run(edinet_index._job_loop(
            db=None, api_key=TEST_KEY, interval_seconds=0,
            sleep=no_sleep, job_poll_seconds=5,
            job_sleep=fake_job_sleep))
    return events


def _job_summary(status, reason=None, failed=0):
    return {"status": status, "processed": failed,
            "succeeded": 0, "failed": failed, "reason": reason}


def test_job_loop_logs_failed_and_skipped_summary_with_reason(
        monkeypatch):
    """ジョブループは summary の failed／skipped を理由付きで
    記録し、同じ理由の繰り返しは抑制する（要対応2）。"""
    db_reason = "解析用DBへ接続できないか、抽出に失敗しました（RuntimeError）"
    key_reason = "EDINET_API_KEY が未設定のため抽出をスキップしました"
    lock_reason = "別の財務系列の抽出が実行中のためスキップしました"
    events = _run_job_loop(monkeypatch, [
        _job_summary("failed", db_reason),
        _job_summary("failed", db_reason),      # 同じ理由は抑制
        _job_summary("skipped", key_reason),
        _job_summary("skipped", key_reason),    # 同じ理由は抑制
        _job_summary("ok"),
        _job_summary("failed", db_reason),      # 回復後は再び記録
        # 個別ジョブの失敗は job_failed で記録済みのため重ねない。
        _job_summary("failed", None, failed=1),
        _job_summary("skipped", lock_reason),
    ])
    assert [(e["event"], e["severity"],
             e["attributes"]["reason"]) for e in events] == [
        ("edinet_financials.job_loop_failed", "ERROR", db_reason),
        ("edinet_financials.job_loop_skipped", "WARNING", key_reason),
        ("edinet_financials.job_loop_failed", "ERROR", db_reason),
        ("edinet_financials.job_loop_skipped", "WARNING", lock_reason),
    ]
    assert all(TEST_KEY not in str(e) for e in events)


def test_job_loop_logs_exception_once_until_recovery(monkeypatch):
    """例外も理由（型名）付きで記録し、繰り返しは抑制する。"""
    events = _run_job_loop(monkeypatch, [
        RuntimeError("boom"),
        RuntimeError("boom"),
        _job_summary("ok"),
        RuntimeError("boom"),
    ])
    assert [(e["event"], e["severity"],
             e["attributes"]["reason"]) for e in events] == [
        ("edinet_financials.job_loop_failed", "ERROR", "RuntimeError"),
        ("edinet_financials.job_loop_failed", "ERROR", "RuntimeError"),
    ]


# ------------------------------------------------------------- 文言・docs・構成

def test_design_registers_user_facing_name():
    _require_tool_module()
    design = (REPO_ROOT / "DESIGN.md").read_text(encoding="utf-8")
    section12 = design.split("## 12. 用語", 1)[1]
    assert "開示書類の財務系列" in section12
    assert "Webの情報を参照する" in section12


def test_docs_describe_financial_series_tool():
    _require_tool_module()
    doc = (REPO_ROOT / "docs" / "domain" / "ai-consultation.md"
           ).read_text(encoding="utf-8")
    assert TOOL_NAME in doc
    assert "開示書類の財務系列" in doc
    assert "IFRS" in doc and "IFRS未対応" not in doc
    assert "日本基準のみ" not in doc
    assert "準備中" in doc
    assert "EDINET" in doc


def test_logs_doc_describes_tool_event():
    _require_tool_module()
    doc = (REPO_ROOT / "docs" / "domain" / "logging.md").read_text(
        encoding="utf-8")
    assert f"ai_tool.{TOOL_NAME}" in doc


def test_compose_web_has_no_edinet_api_key():
    """回帰ガード: webにキーを渡さない構成を保つ（PR1から継続）。"""
    compose = (REPO_ROOT / "docker-compose.yml").read_text(
        encoding="utf-8")
    web_section = compose.split("\n  web:", 1)[1].split(
        "\n  pdf-converter:", 1)[0]
    assert "EDINET_API_KEY" not in web_section
    assert "ANALYSIS_DATABASE_URL" in web_section
    index_section = compose.split("\n  analysis-index:", 1)[1]
    assert "EDINET_API_KEY" in index_section


# ------------------------------------------------- 実物確認で分かった形
# 訂正書類（130/170）は一覧APIで対象期間が空で、親書類への参照
# （parentDocID）だけを持つ（2026-12-11に実物で確認）。親から
# 期間を引き継いで訂正を優先し、親の無い期間なし書類は除く。

def test_select_correction_inherits_period_from_parent():
    original = _doc_dict("S100ORIG")
    correction = _doc_dict(
        "S100CORR", doc_type_code="130", parent_doc_id="S100ORIG",
        period_start=None, period_end=None,
        submit_datetime=datetime(2026, 8, 1, 15, 0))
    orphan = _doc_dict(
        "S100ORPH", doc_type_code="130", parent_doc_id="S100NONE",
        period_start=None, period_end=None,
        submit_datetime=datetime(2026, 9, 1, 15, 0))
    selected = select_target_documents(
        [original, correction, orphan])
    assert len(selected["annual"]) == 1
    assert selected["annual"][0]["document"]["doc_id"] == "S100CORR"
    assert selected["annual"][0]["document"]["period_end"] == \
        date(2026, 3, 31)
    assert [d["doc_id"] for d in
            selected["annual"][0]["fallback_documents"]] == ["S100ORIG"]


def test_parse_skips_blank_and_unknown_context_rows():
    rows = _annual_rows(CURRENT_VALUES)
    rows.append([""] * 9)
    rows.append(_csv_row(
        EXPECTED_ELEMENTS["net_sales"], "FilingDateInstant", 1))
    result = parse_financial_csv(_financial_csv_bytes(rows))
    assert result["current"]["net_sales"] == \
        CURRENT_VALUES["net_sales"]
    with pytest.raises(ValueError):
        parse_financial_csv(_financial_csv_bytes([["x", "y"]]))


def test_process_without_analysis_db_url_skips(financial_env):
    module = _require_financials_module()
    summary = asyncio.run(module.process_pending_jobs(
        api_key=TEST_KEY, interval_seconds=0, sleep=financial_env.sleep))
    assert summary["status"] == "skipped"
    assert "ANALYSIS_DATABASE_URL" in summary["reason"]


def test_process_db_failure_returns_failed_without_url(financial_env):
    module = _require_financials_module()

    def broken_factory():
        raise RuntimeError(
            "postgresql://stock:secret-password@db/stock_analysis")

    summary = _process(module, financial_env, db=broken_factory)
    assert summary["status"] == "failed"
    assert "secret-password" not in summary["reason"]
    assert "postgresql://" not in summary["reason"]


def test_process_json_error_without_status(financial_env, analysis_db):
    module = _require_financials_module()
    _seed_document(analysis_db)
    financial_env.http.responses["S100TEST1"] = _FakeResponse(
        status_code=200, content=b"{}",
        content_type="application/json")
    summary = _request_and_process(module, financial_env, analysis_db)
    assert summary["failed"] == 1
    assert module.get_cached_series(
        analysis_db, "9999")["job"]["reason"]


def test_process_unknown_standard_and_missing_period_start(
        analysis_db, financial_env):
    module = _require_financials_module()
    _seed_document(analysis_db, period_start=None)
    rows = [_csv_row("jpcrp_cor:SomethingElse",
                     "CurrentYearDuration", 1)]
    financial_env.http.responses["S100TEST1"] = _FakeResponse(
        content=_zip_bytes(_financial_csv_bytes(rows)))
    summary = _request_and_process(module, financial_env, analysis_db)
    assert summary["status"] == "ok"
    result = module.get_cached_series(analysis_db, "9999")
    assert result["annual"][0]["basis"] is None
    assert result["annual"][0]["period_start"] is None


def test_get_cached_series_without_documents_table(analysis_db):
    module = _require_financials_module()
    module.ensure_financial_schema(analysis_db)
    analysis_db.execute("DROP TABLE IF EXISTS edinet_documents")
    analysis_db.commit()
    assert module.get_cached_series(
        analysis_db, "9999")["status"] == "missing"


def test_format_series_without_periods():
    tool = _require_tool_module()
    text = tool.format_financial_series(_series_result(annual=[]))
    assert "データがありません" in text
