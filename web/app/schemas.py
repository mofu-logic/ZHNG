"""API のリクエスト／レスポンススキーマ（Pydantic モデル）。

main.py から切り出した定義のみを置く。config.py（ACCOUNT_TYPES）と
settings.py（設定の既定値・パターン）にのみ依存し、main.py は
import しない（循環 import を作らない）。
"""

import math
import re
from datetime import date, datetime
from typing import Annotated
from urllib.parse import urlparse

from pydantic import (
    BaseModel,
    Field,
    StrictInt,
    StringConstraints,
    field_validator,
    model_validator,
)

from app.config import (
    ACCOUNT_TYPES,
    BENEFIT_APPLICATION_STATUSES,
    BENEFIT_STATUSES,
    BENEFIT_TYPES,
    DISTRIBUTION_COURSES,
)
from app.settings import (
    DEFAULT_BENEFIT_DEADLINE_ALERT_DAYS,
    DEFAULT_LOG_RETENTION_DAYS,
    MAX_BENEFIT_DEADLINE_ALERT_DAYS,
    MAX_LOG_RETENTION_DAYS,
)


def _validate_benefit_status(v):
    if v is not None and v not in BENEFIT_STATUSES:
        raise ValueError(
            "優待は" + "・".join(BENEFIT_STATUSES)
            + "のいずれかを指定してください"
        )
    return v


def _validate_benefit_record_months(v):
    """権利確定月は1〜12の整数の配列だけを受け付け、正規形にそろえる。

    未入力（None）は空配列へのクリアとして扱う。並びは昇順にし、
    重複は取り除く（チェックボックス入力では重複・順序は生じない
    ため、保存側で正規形にそろえる、Issue #579）。整数でない値
    （文字列・小数など）は StrictInt が弾く。
    """
    if v is None:
        return []
    if any(not 1 <= m <= 12 for m in v):
        raise ValueError("権利確定月は1月から12月の間で指定してください")
    return sorted(set(v))


def _validate_benefit_official_url(v):
    """公式優待ページURLは http／https の絶対URLだけを受け付ける。

    空文字と None は未入力へのクリアとして扱う（他の優待項目の
    null クリアと同じ、Issue #579）。それ以外でURLとして読めない
    値・http／https 以外のスキームは弾き、何も保存しない。
    """
    if v is None:
        return None
    v = v.strip()
    if not v:
        return None
    parsed = urlparse(v)
    try:
        # 不正なポート表記は .port の参照で ValueError になる
        _ = parsed.port
        host = parsed.hostname
    except ValueError:
        host = None
    if (parsed.scheme not in ("http", "https") or not host
            or re.search(r"[\s<>\"\\]", v)):
        raise ValueError(
            "公式優待ページURLは http:// または https:// で始まる"
            "URLで入力してください")
    return v


def _validate_account_type(v):
    """口座区分は許可リスト（ACCOUNT_TYPES）の値だけを受け付ける。

    None（口座区分なし＝保有に連動しない）はそのまま通す。
    """
    if v is not None and v not in ACCOUNT_TYPES:
        raise ValueError(
            "口座は" + "・".join(ACCOUNT_TYPES)
            + "のいずれかを指定してください"
        )
    return v


class BuyIn(BaseModel):
    code: Annotated[str, StringConstraints(strip_whitespace=True,
                                           min_length=1)]
    name: str | None = None
    avg_price: float | None = Field(default=None, ge=0)
    shares: int | None = Field(default=None, ge=0)
    # 銘柄の方針（Issue #582）。送れば銘柄の方針へ反映し
    # （空文字は消す）、送らなければ既存の方針を引き継ぐ。
    policy: str | None = None
    trigger_note: str | None = None
    note: str | None = None
    status: str | None = None
    account_type: str | None = None
    order_start_date: date | None = None
    executed_date: date | None = None
    executed_shares: int | None = Field(default=None, ge=0)
    broker: str | None = None
    baseline_included: bool | None = None
    benefit_status: str | None = None

    @field_validator("account_type")
    @classmethod
    def _account_type_allowed(cls, v):
        return _validate_account_type(v)

    @field_validator("benefit_status")
    @classmethod
    def _benefit_status_allowed(cls, v):
        return _validate_benefit_status(v)


class SaleIn(BaseModel):
    code: Annotated[str, StringConstraints(strip_whitespace=True,
                                           min_length=1)]
    name: str | None = None
    buy_price: float | None = Field(default=None, ge=0)
    sell_price: float | None = Field(default=None, ge=0)
    sell_shares: int | None = Field(default=None, ge=0)
    executed_shares: int | None = Field(default=None, ge=0)
    order_start_date: date | None = None
    executed_date: date | None = None
    profit: float | None = None
    status: str | None = None
    memo: str | None = None
    account_type: str | None = None
    broker: str | None = None
    baseline_included: bool | None = None

    @field_validator("account_type")
    @classmethod
    def _account_type_allowed(cls, v):
        return _validate_account_type(v)


class StockEventIn(BaseModel):
    kind: str
    code: Annotated[str, StringConstraints(strip_whitespace=True,
                                           min_length=1)]
    account_type: str | None = None
    broker: str | None = None
    event_date: date
    ratio_from: int | None = Field(default=None, gt=0)
    ratio_to: int | None = Field(default=None, gt=0)
    fraction_price: float | None = Field(default=None, ge=0)
    # 133b: transfer / reprice pair fields.
    from_account_type: str | None = None
    from_broker: str | None = None
    to_account_type: str | None = None
    to_broker: str | None = None
    shares: int | None = Field(default=None, gt=0)
    # 133c: other acquisition field (the inherited per-share price).
    price: float | None = Field(default=None, ge=0)
    # 133b: code change fields.
    new_code: str | None = None
    allocated_shares: int | None = Field(default=None, gt=0)

    @field_validator("account_type", "from_account_type",
                     "to_account_type")
    @classmethod
    def _account_type_allowed(cls, v):
        return _validate_account_type(v)


class ExecutionIn(BaseModel):
    executed_date: date
    executed_shares: int = Field(gt=0)
    price: float = Field(ge=0)
    baseline_included: bool | None = None


class CorrectionIn(BaseModel):
    # None (no date) is allowed only when executed_shares == 0:
    # a date has meaning only when there are executions.
    executed_date: date | None = None
    executed_shares: int = Field(ge=0)
    price: float = Field(ge=0)

    @model_validator(mode="after")
    def _date_required_with_shares(self):
        if self.executed_shares > 0 and self.executed_date is None:
            raise ValueError(
                "約定日は約定株数が0の場合のみ省略できます")
        return self


class BaselineCorrectionIn(BaseModel):
    event_date: date
    abs_shares: int = Field(ge=0)
    abs_avg_price: float = Field(ge=0)


class TradeDeletePreviewOut(BaseModel):
    shares_before: int
    shares_after: int
    avg_before: float | None
    avg_after: float | None


class CorrectionPreviewOut(TradeDeletePreviewOut):
    crosses_baseline_on: date | None
    # 売却の訂正プレビューだけが損益の前後を返す（買いでは null）。
    # 約定合計が 0 になる訂正では訂正後の損益は無いため null。
    profit_before: float | None = None
    profit_after: float | None = None


class BenefitIn(BaseModel):
    # 判断項目（judgment_on 等）は #114 で stock_judgments 側へ移った
    # ため、ここでは扱わない（送られても Pydantic が無視する）。
    # 優待体感額の上限は100万円（#616）。inf（溢れ含む）も弾く。
    benefit_value: float | None = Field(
        default=None, ge=0, le=1_000_000, allow_inf_nan=False
    )
    benefit_desc: str | None = None
    benefit_status: str | None = None
    benefit_record_months: list[StrictInt] | None = None
    benefit_official_url: str | None = None

    @field_validator("benefit_status")
    @classmethod
    def _benefit_status_allowed(cls, v):
        return _validate_benefit_status(v)

    @field_validator("benefit_record_months")
    @classmethod
    def _benefit_record_months_valid(cls, v):
        return _validate_benefit_record_months(v)

    @field_validator("benefit_official_url")
    @classmethod
    def _benefit_official_url_valid(cls, v):
        return _validate_benefit_official_url(v)


class StockJudgmentIn(BaseModel):
    judgment_note: str | None = None
    policy: str | None = None
    funding_target: bool | None = None


class StockJudgmentOut(BaseModel):
    code: str
    judgment_on: date | None
    judgment_note: str | None
    policy: str | None
    funding_target: bool | None


class SettingsIn(BaseModel):
    tax_rate_pct: float = Field(ge=0, le=100)
    target_dividend_total: float = Field(ge=0)
    target_yield_buy_pct: float = Field(ge=0)
    target_yield_now_pct: float = Field(ge=0)
    target_yield_portfolio_pct: float = Field(ge=0)
    log_retention_days: int = Field(
        default=DEFAULT_LOG_RETENTION_DAYS, ge=1,
        le=MAX_LOG_RETENTION_DAYS)
    otel_enabled: bool = False
    otel_endpoint: str | None = None
    swagger_enabled: bool = False
    hide_result_dialog: bool = False
    benefit_deadline_alert_days: int = Field(
        default=DEFAULT_BENEFIT_DEADLINE_ALERT_DAYS, ge=0,
        le=MAX_BENEFIT_DEADLINE_ALERT_DAYS
    )


class KpiCardIn(BaseModel):
    id: str
    visible: bool


class KpiCardsIn(BaseModel):
    columns: int = Field(ge=1, le=5)
    cards: list[KpiCardIn]


class KpiCardsOut(BaseModel):
    columns: int
    cards: list[KpiCardIn]


class BuyOut(BaseModel):
    id: int
    code: str | None
    name: str | None
    avg_price: float | None
    shares: int | None
    policy: str | None
    trigger_note: str | None
    note: str | None
    status: str
    account_type: str | None
    cancelled_at: datetime | None
    order_start_date: date | None
    executed_date: date | None
    executed_shares: int | None
    broker: str | None


class SaleOut(BaseModel):
    id: int
    code: str | None
    name: str | None
    buy_price: float | None
    sell_price: float | None
    sell_shares: int | None
    executed_shares: int | None
    order_start_date: date | None
    executed_date: date | None
    profit: float | None
    status: str
    memo: str | None
    account_type: str | None
    cancelled_at: datetime | None
    broker: str | None


class BenefitOut(BaseModel):
    code: str
    name: str | None
    dividend_forecast: float | None
    dividend_disc_date: date | None = None
    benefit_value: float | None
    benefit_desc: str | None
    benefit_status: str | None
    benefit_record_months: list[int] = Field(default_factory=list)
    benefit_official_url: str | None = None
    benefit_updated_on: date | None = None


class SettingsOut(BaseModel):
    tax_rate_pct: float
    target_dividend_total: float
    target_dividend_after_tax: int
    target_monthly_dividend: int
    target_monthly_income: int
    target_yield_buy_pct: float
    target_yield_now_pct: float
    target_yield_portfolio_pct: float
    log_retention_days: int
    otel_enabled: bool
    otel_endpoint: str
    swagger_enabled: bool
    hide_result_dialog: bool
    benefit_deadline_alert_days: int


class HoldingIn(BaseModel):
    code: Annotated[str, StringConstraints(strip_whitespace=True,
                                           min_length=1)]
    # 保有のキーは（銘柄コード・口座・証券会社）。手動追加でも
    # 証券会社は必須で、登録済みかどうかはルート側で検証する
    # （Issue #520）。前後の空白は取り除く。
    broker: Annotated[str, StringConstraints(strip_whitespace=True,
                                             min_length=1)]
    account_type: Annotated[str, StringConstraints(strip_whitespace=True,
                                                   min_length=1)]
    avg_price: float = Field(ge=0)
    shares: int = Field(ge=0)

    @field_validator("account_type")
    @classmethod
    def _account_type_allowed(cls, v):
        return _validate_account_type(v)


class HoldingOut(BaseModel):
    id: int
    code: str
    name: str | None
    account_type: str
    avg_price: float | None
    shares: int
    broker: str | None


class HoldingEventOut(BaseModel):
    id: int
    code: str
    account_type: str
    kind: str
    source_type: str
    source_id: int | None
    # New-model events (baselines and other non-delta kinds) carry
    # no delta or before/after state, so these three are nullable.
    delta_shares: int | None
    shares_before: int | None
    shares_after: int | None
    avg_price_before: float | None
    avg_price_after: float | None
    reverses_event_id: int | None
    created_at: datetime
    broker: str | None
    event_date: date | None
    abs_shares: int | None
    abs_avg_price: float | None
    price: float | None
    corrects_event_id: int | None
    voided_at: datetime | None
    not_in_baseline: bool
    ratio: float | None
    event_group_id: str | None


class HoldingImportFailureOut(BaseModel):
    row: int
    reason: str


class HoldingImportDiscrepancyOut(BaseModel):
    code: str
    account_type: str
    before_shares: int
    csv_shares: int


class CsvImportPresetOut(BaseModel):
    id: int
    kind: str
    name: str
    mapping: dict[str, str]
    has_header: bool
    broker: str


class CsvImportPresetIn(BaseModel):
    kind: str
    name: str
    mapping: dict[str, str]
    has_header: bool = True
    broker: str


class CsvImportPresetUpdateIn(BaseModel):
    mapping: dict[str, str]
    has_header: bool = True
    broker: str


class CsvImportPresetRenameIn(BaseModel):
    name: str


class HoldingImportOut(BaseModel):
    baselines: int
    failed: int
    failures: list[HoldingImportFailureOut]
    discrepancies: list[HoldingImportDiscrepancyOut]
    # 先頭行をヘッダ行として読み飛ばしたか（Issue #529）。
    # 結果表示で黙って落とさないために返す。
    header_skipped: bool
    # 名前を入れてインポートが実行できたときに自動保存した
    # カラム設定（Issue #914）。保存しなかった場合は None。
    saved_preset: CsvImportPresetOut | None = None


class HoldingAlignIn(BaseModel):
    shares: int = Field(ge=0)
    avg_price: float | None = Field(default=None, ge=0)
    benefit_status: str | None = None

    @field_validator("benefit_status")
    @classmethod
    def _benefit_status_allowed(cls, v):
        return _validate_benefit_status(v)

    @field_validator("avg_price")
    @classmethod
    def _avg_price_required_for_positive_shares(cls, v, info):
        if v is None and (info.data.get("shares") or 0) > 0:
            raise ValueError(
                "株数が0より大きい場合は平均取得単価を指定してください"
            )
        return v


def _validate_benefit_type(v):
    if v is not None and v not in BENEFIT_TYPES:
        raise ValueError(
            "型は" + "・".join(BENEFIT_TYPES)
            + "のいずれかを指定してください"
        )
    return v


def _validate_benefit_application_status(v):
    if v is not None and v not in BENEFIT_APPLICATION_STATUSES:
        raise ValueError(
            "申込状態は" + "・".join(BENEFIT_APPLICATION_STATUSES)
            + "のいずれかを指定してください"
        )
    return v


def _validate_arrival_dates(v):
    """届いた日は日付（YYYY-MM-DD）の配列だけを受け付ける。

    連結テキストや単一の文字列、数値は弾く（Issue #629）。
    明示した null は従来どおりその項目を消す意味で通す。
    """
    if v is None:
        return v
    if not isinstance(v, list):
        raise ValueError("届いた日は日付の配列で指定してください")
    for item in v:
        if isinstance(item, datetime) or not isinstance(
                item, (str, date)):
            raise ValueError(
                "届いた日は日付の配列で指定してください")
        if isinstance(item, str) and not re.fullmatch(
                r"\d{4}-\d{2}-\d{2}", item):
            raise ValueError(
                "届いた日は YYYY-MM-DD 形式の日付で指定してください")
    return v


class BenefitMemoIn(BaseModel):
    shareholder_no: str | None = None
    benefit_type: str | None = None
    form_arrival_dates: list[date] | None = None
    application_deadline: date | None = None
    item_arrival_dates: list[date] | None = None
    application_status: str | None = None
    memo: str | None = None

    @field_validator("benefit_type")
    @classmethod
    def _benefit_type_allowed(cls, v):
        return _validate_benefit_type(v)

    @field_validator("application_status")
    @classmethod
    def _application_status_allowed(cls, v):
        return _validate_benefit_application_status(v)

    @field_validator("form_arrival_dates", "item_arrival_dates",
                     mode="before")
    @classmethod
    def _arrival_dates_are_date_list(cls, v):
        return _validate_arrival_dates(v)


class BenefitMemoOut(BaseModel):
    code: str
    name: str | None
    benefit_status: str | None
    shareholder_no: str | None
    benefit_type: str | None
    form_arrival_dates: list[date]
    application_deadline: date | None
    item_arrival_dates: list[date]
    application_status: str | None
    memo: str | None


class CandidateIn(BaseModel):
    code: str = Field(min_length=4, max_length=5, pattern=r"^[0-9A-Za-z]+$")


class CandidateOut(BaseModel):
    code: str
    name: str | None
    benefit_status: str | None = None
    benefit_value: float | None = None
    benefit_desc: str | None = None
    benefit_record_months: list[int] = Field(default_factory=list)
    benefit_official_url: str | None = None
    benefit_updated_on: date | None = None
    benefit_yield: float | None = None
    priority: str | None = None
    price_is_prev_close: bool = False
    added_at: str | None
    snap_date: date | None
    close_price: float | None
    prev_close: float | None
    change: float | None
    change_pct: float | None
    dividend_forecast: float | None
    dividend_disc_date: date | None = None
    dividend_yield: float | None
    per: float | None
    pbr: float | None
    pbr_disc_date: date | None = None
    equity_ratio: float | None
    equity_ratio_disc_date: date | None = None
    roe: float | None = None
    roe_disc_date: date | None = None
    policy: str | None
    memo: str | None
    target_price: float | None
    # 銘柄詳細の保存後に判断更新日の表示を更新するために返す
    judgment_updated_on: date | None = None
    reached: bool


class CandidateUpdateIn(BaseModel):
    policy: str | None = None
    memo: str | None = None
    target_price: float | None = Field(default=None, ge=0)
    priority: str | None = Field(default=None, pattern=r"^[ABC]$")


class StockResolveOut(BaseModel):
    code: str
    name: str


class BrokerIn(BaseModel):
    name: Annotated[str, StringConstraints(strip_whitespace=True,
                                             min_length=1, max_length=100)]


class BrokerMoveIn(BaseModel):
    direction: str = Field(pattern=r"^(up|down)$")


class BrokerOut(BaseModel):
    name: str
    holdings: int
    buy_lots: int
    sales: int
    holding_events: int


class AssetItemCreateIn(BaseModel):
    category: str = Field(pattern=r"^(investing|cash|pension)$")


class AssetItemUpdateIn(BaseModel):
    name: Annotated[str, StringConstraints(strip_whitespace=True,
                                           min_length=1, max_length=100)]
    amount_yen: int = Field(ge=0)
    monthly_contribution_yen: int | None = Field(default=None, ge=0)


class AssetItemOut(BaseModel):
    id: int
    category: str
    kind: str
    name: str
    amount_yen: int
    monthly_contribution_yen: int | None
    imported_at: datetime | None


class AssetCategoryOut(BaseModel):
    key: str
    label: str
    description: str
    items: list[AssetItemOut]
    subtotal_yen: int


class AssetViewOut(BaseModel):
    categories: list[AssetCategoryOut]
    total_yen: int
    stock_value_diff_yen: int | None
    investment_trust_value_diff_yen: int | None
    stock_value_yen: int
    investment_trust_value_yen: int


class AssetMutationOut(AssetViewOut):
    item: AssetItemOut


class StockValuesOut(BaseModel):
    stock_value_yen: int
    investment_trust_value_yen: int


class SavedAssetItemIn(BaseModel):
    category: str = Field(pattern=r"^(investing|cash|pension)$")
    kind: str = Field(
        pattern=r"^(stock|investment_trust|bank_deposit|broker_cash"
                r"|public_pension|dc|ideco|custom)$")
    name: Annotated[str, StringConstraints(strip_whitespace=True,
                                           min_length=1, max_length=100)]
    amount_yen: int = Field(ge=0)
    monthly_contribution_yen: int | None = Field(default=None, ge=0)


class SavedAssetStateCreateIn(BaseModel):
    name: Annotated[str, StringConstraints(strip_whitespace=True,
                                           min_length=1, max_length=100)]
    # 必須項目の縛りは入れない（Issue #850）。項目が1つも無い
    # 状態でも保存できる。
    items: list[SavedAssetItemIn]


class SavedAssetStateOverwriteIn(BaseModel):
    items: list[SavedAssetItemIn]


class SavedAssetStateOut(BaseModel):
    id: int
    name: str
    saved_at: datetime


class SavedAssetStateViewOut(AssetViewOut):
    id: int
    name: str
    saved_at: datetime
    current_total_yen: int


class ExpenseItemCreateIn(BaseModel):
    category: str = Field(
        pattern=r"^(living_expenses|housing_individual"
                r"|tax_social_insurance)$")


class ExpenseItemUpdateIn(BaseModel):
    # 住居費・個別費用は入力途中の行を残すため、項目名・金額・
    # 毎月／毎年・タイプ・年数の空欄（未設定）を許す（Issue
    # #854）。既存分類の必須はサービス層で分類ごとに検証する。
    name: Annotated[str, StringConstraints(strip_whitespace=True,
                                           max_length=100)]
    amount_yen: int | None = Field(default=None, ge=0)
    period: str | None = Field(default=None,
                               pattern=r"^(monthly|annual)$")
    item_type: str | None = Field(
        default=None, pattern=r"^(periodic|until|from|once)$")
    years: int | None = Field(default=None, ge=1)


class ExpenseItemOut(BaseModel):
    id: int
    category: str
    kind: str
    name: str
    amount_yen: int | None
    period: str | None
    period_label: str | None
    item_type: str | None
    item_type_label: str | None
    years: int | None
    is_complete: bool
    # 開始時（1年目）の年額。初年度にかからない・未完成は null。
    first_year_amount_yen: int | None
    annual_amount_yen: int | None
    period_editable: bool


class ExpenseCategoryOut(BaseModel):
    key: str
    label: str
    description: str
    items: list[ExpenseItemOut]
    subtotal_annual_yen: int
    # 「一度だけ」の別合計（住居費・個別費用だけ。他は0）。
    once_total_yen: int


class ExpenseViewOut(BaseModel):
    categories: list[ExpenseCategoryOut]
    total_annual_yen: int


class ExpenseMutationOut(ExpenseViewOut):
    item: ExpenseItemOut


class SavedExpenseItemIn(BaseModel):
    kind: str = Field(
        pattern=r"^(custom|pension_premium|additional_pension"
                r"|health_insurance|resident_tax|income_tax)$")
    # 完成した行だけ保存できる。項目名の空欄はサービス層で
    # 理由を示して拒否する（Issue #856）。
    name: Annotated[str, StringConstraints(strip_whitespace=True,
                                           max_length=100)]
    amount_yen: int | None = Field(default=None, ge=0)
    period: str | None = Field(default=None,
                               pattern=r"^(monthly|annual)$")
    item_type: str | None = Field(
        default=None, pattern=r"^(periodic|until|from|once)$")
    years: int | None = Field(default=None, ge=1)


class SavedExpenseStateCreateIn(BaseModel):
    category: str = Field(
        pattern=r"^(living_expenses|housing_individual"
                r"|tax_social_insurance)$")
    name: Annotated[str, StringConstraints(strip_whitespace=True,
                                           min_length=1, max_length=100)]
    # 必須項目の縛りは入れない。項目が1つも無い状態でも保存できる。
    items: list[SavedExpenseItemIn]


class SavedExpenseStateOverwriteIn(BaseModel):
    items: list[SavedExpenseItemIn]


class SavedExpenseStateOut(BaseModel):
    id: int
    category: str
    name: str
    saved_at: datetime


class SavedExpenseStateViewOut(SavedExpenseStateOut):
    items: list[ExpenseItemOut]
    subtotal_annual_yen: int
    once_total_yen: int



class IncomeItemUpdateIn(BaseModel):
    # 入力途中の任意項目は空欄（未設定）を許す（Issue #1008）。
    # 配当・分配金の固定の形はサービス層で検証する。
    name: Annotated[str, StringConstraints(strip_whitespace=True,
                                           max_length=100)]
    amount_yen: int | None = Field(default=None, ge=0)
    period: str | None = Field(default=None,
                               pattern=r"^(monthly|annual)$")
    item_type: str | None = Field(
        default=None, pattern=r"^(periodic|until|from|once)$")
    years: int | None = Field(default=None, ge=1, le=100)


class IncomeItemOut(BaseModel):
    id: int
    kind: str
    name: str
    amount_yen: int | None
    period: str | None
    item_type: str | None
    item_type_label: str | None
    years: int | None
    imported_at: datetime | None
    is_complete: bool
    # 1年目の年額。1年目に入らない・未完成・一度だけは null。
    first_year_amount_yen: int | None
    deletable: bool
    name_editable: bool


class IncomeYearlyOut(BaseModel):
    year_index: int
    dividend_yen: int
    distribution_yen: int
    other_yen: int
    amount_yen: int


class IncomeViewOut(BaseModel):
    items: list[IncomeItemOut]
    subtotal_annual_yen: int
    once_total_yen: int
    yearly: list[IncomeYearlyOut]


class IncomeMutationOut(IncomeViewOut):
    item: IncomeItemOut


class IncomeForecastValuesOut(BaseModel):
    dividend_yen: int
    distribution_yen: int


class SavedIncomeItemIn(BaseModel):
    kind: str = Field(
        pattern=r"^(dividend|distribution|custom)$")
    name: Annotated[str, StringConstraints(strip_whitespace=True,
                                           max_length=100)]
    amount_yen: int | None = Field(default=None, ge=0)
    period: str | None = Field(default=None,
                               pattern=r"^(monthly|annual)$")
    item_type: str | None = Field(
        default=None, pattern=r"^(periodic|until|from|once)$")
    years: int | None = Field(default=None, ge=1, le=100)


class SavedIncomeStateCreateIn(BaseModel):
    name: Annotated[str, StringConstraints(strip_whitespace=True,
                                           min_length=1, max_length=100)]
    items: list[SavedIncomeItemIn]


class SavedIncomeStateOverwriteIn(BaseModel):
    items: list[SavedIncomeItemIn]


class SavedIncomeStateOut(BaseModel):
    id: int
    name: str
    saved_at: datetime


class SavedIncomeStateViewOut(SavedIncomeStateOut, IncomeViewOut):
    pass


class AssetTrendCombinationOut(BaseModel):
    id: int
    name: str
    is_visible: bool
    asset_state_id: int | None
    income_state_id: int | None
    living_expense_state_id: int | None
    housing_expense_state_id: int | None
    tax_expense_state_id: int | None
    start_age: int
    yield_main_percent: float
    yield_pension_percent: float
    cash_reserve_yen: int
    inflation_living_housing_percent: float
    inflation_tax_percent: float
    pension_start_age: int
    contribution_end_age: int
    dividend_growth_percent: float
    distribution_growth_percent: float
    color: str
    dash: str


class AssetTrendOptionOut(BaseModel):
    id: int
    name: str


class AssetTrendOptionsOut(BaseModel):
    asset: list[AssetTrendOptionOut]
    income: list[AssetTrendOptionOut]
    living_expenses: list[AssetTrendOptionOut]
    housing_individual: list[AssetTrendOptionOut]
    tax_social_insurance: list[AssetTrendOptionOut]


class AssetTrendRowOut(BaseModel):
    age: int
    year_index: int
    expense_yen: float
    pension_income_yen: float
    annual_income_yen: float
    total_yen: float


class AssetTrendSeriesOut(BaseModel):
    combination_id: int
    name: str
    label: str
    color: str
    dash: str
    rows: list[AssetTrendRowOut]


class AssetTrendKpiLineOut(BaseModel):
    combination_id: int
    name: str
    color: str
    dash: str
    value: float | None
    is_negative: bool


class AssetTrendKpiOut(BaseModel):
    key: str
    label: str
    sub: str | None
    lines: list[AssetTrendKpiLineOut]


class AssetTrendTableTotalOut(BaseModel):
    combination_id: int
    name: str
    total_yen: float | None


class AssetTrendTableRowOut(BaseModel):
    age: int
    year_index: int
    expense_yen: float
    pension_income_yen: float
    annual_income_yen: float
    totals: list[AssetTrendTableTotalOut]


class AssetTrendViewOut(BaseModel):
    combinations: list[AssetTrendCombinationOut]
    editing_combination_id: int
    options: AssetTrendOptionsOut
    notices: list[str]
    series: list[AssetTrendSeriesOut]
    editing_rows: list[AssetTrendRowOut]
    kpis: list[AssetTrendKpiOut]
    table_rows: list[AssetTrendTableRowOut]


class AssetTrendCombinationUpdateIn(BaseModel):
    name: Annotated[str, StringConstraints(strip_whitespace=True,
                                           min_length=1, max_length=30)]
    is_visible: bool
    asset_state_id: int | None = None
    income_state_id: int | None = None
    living_expense_state_id: int | None = None
    housing_expense_state_id: int | None = None
    tax_expense_state_id: int | None = None
    start_age: int = Field(ge=20, le=99)
    yield_main_percent: float = Field(
        ge=-10, le=20, allow_inf_nan=False)
    yield_pension_percent: float = Field(
        ge=-10, le=20, allow_inf_nan=False)
    cash_reserve_yen: int = Field(ge=0, le=10_000_000_000)
    inflation_living_housing_percent: float = Field(
        ge=-5, le=20, allow_inf_nan=False)
    inflation_tax_percent: float = Field(
        ge=-5, le=20, allow_inf_nan=False)
    pension_start_age: int = Field(ge=60, le=75)
    contribution_end_age: int = Field(ge=20, le=100)
    # 配当・分配金の上昇率（初期値0%、Issue #1008）。
    dividend_growth_percent: float = Field(
        default=0.0, ge=-5, le=20, allow_inf_nan=False)
    distribution_growth_percent: float = Field(
        default=0.0, ge=-5, le=20, allow_inf_nan=False)


class AssetTrendCombinationDraftIn(AssetTrendCombinationUpdateIn):
    combination_id: int


class AssetTrendCombinationDuplicateIn(BaseModel):
    source_combination_id: int
    # 名前をつけて追加（Issue #880）。未指定なら重ならない
    # 自動名。draft があれば下書きの内容を複製する。
    name: Annotated[str, StringConstraints(
        strip_whitespace=True, min_length=1,
        max_length=30)] | None = None
    draft: AssetTrendCombinationUpdateIn | None = None


class AssetTrendVisibilityIn(BaseModel):
    is_visible: bool
    draft: AssetTrendCombinationDraftIn | None = None


class AssetTrendEditingIn(BaseModel):
    combination_id: int


class InvestmentTrustIn(BaseModel):
    fund_name: Annotated[str, StringConstraints(
        strip_whitespace=True, min_length=1, max_length=200)]
    broker: Annotated[str, StringConstraints(
        strip_whitespace=True, min_length=1, max_length=100)]
    # 口座区分・分配金の取扱い・分配金は未設定（null）を許し、
    # 省略時も初期値で埋めず空とする（Issue #657）。
    # 投資信託の口座区分は証券会社の記載そのままの文字列で
    # 保持し、株式側の許可リスト（ACCOUNT_TYPES）では弾かない
    # （Issue #659）。検証は下の _trust_account_type が担う。
    account_type: str | None = None
    distribution_course: str | None = Field(
        default=None,
        pattern="^(" + "|".join(DISTRIBUTION_COURSES) + ")$")
    units: int = Field(ge=0)
    base_price_yen: float = Field(ge=0)
    # データ更新日は入力項目に無い。投入日を自動設定する（#655）。
    # 旧クライアントが base_date を送っても無視する。
    avg_acquisition_amount_yen: float = Field(ge=0)
    monthly_distribution_yen: int | None = Field(default=None, ge=0)

    @field_validator("account_type")
    @classmethod
    def _trust_account_type(cls, v):
        # 正規化は前後の空白（全角空白含む）の除去だけとし、
        # 全角／半角・内部空白の違いは別表記として保持する。
        # 空（null・空文字・空白だけ）は未設定。最大100字は
        # 空白除去後の長さで見る（Issue #659）。
        if v is None:
            return None
        v = v.strip()
        if not v:
            return None
        if len(v) > 100:
            raise ValueError(
                "口座区分は100文字以内で入力してください")
        return v

    @field_validator("base_price_yen",
                     "avg_acquisition_amount_yen")
    @classmethod
    def _price_finite(cls, v):
        if not math.isfinite(v):
            raise ValueError("金額が数値として解釈できません")
        return v


class InvestmentTrustOut(BaseModel):
    id: int
    fund_name: str
    broker: str
    account_type: str | None
    distribution_course: str | None
    units: int
    base_price_yen: float
    base_date: date
    evaluation_amount_yen: int
    avg_acquisition_amount_yen: float
    profit_yen: int
    monthly_distribution_yen: int | None


class InvestmentTrustListOut(BaseModel):
    items: list[InvestmentTrustOut]
    evaluation_total_yen: int
    profit_total_yen: int
    annual_distribution_yen: int


class InvestmentTrustImportFailureOut(BaseModel):
    row: int
    reason: str


class InvestmentTrustImportOut(BaseModel):
    imported: int
    failed: int
    failures: list[InvestmentTrustImportFailureOut]
    header_skipped: bool
    saved_preset: CsvImportPresetOut | None = None
