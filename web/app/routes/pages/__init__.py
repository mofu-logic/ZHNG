"""画面系ルート（HTML ページ）。

main.py から分割した画面ハンドラと、画面だけが使うヘルパーを
APIRouter としてここに置く（#78 単位2a）。main.py 側の基盤系
（fetch_all 等）には依存しない。

行シリアライザ（_date_out / _benefit_memo_out / _candidate_out
など）は routes/serializers.py に集約した（#78 単位2b-1）。
画面はそこから import して使う（このモジュールから main.py を
import する方向は作らない）。

#199 第2次分割：画面ごとにサブパッケージ内のモジュールへ分けた
（dashboard／summary／orders／master／
benefit_memos／settings／candidates）。複数画面・画面外から使う
ヘルパーは common.py に置く。router は各画面モジュールの router を
集約したもので、main.py／routes/holdings.py が使う
_prev_trading_date は common から再公開する（従来の
app.routes.pages 経由の import を保つため）。
データ更新画面（data.py）も #640 で手動取得の入口を廃止し、
注入が不要になったためこの集約に含める。
"""
from fastapi import APIRouter

from app.routes.pages import (
    ai_consultation,
    ai_screening,
    asset_trend,
    assets,
    benefit_memos,
    candidates,
    component_catalog,
    dashboard,
    data,
    expenses,
    logs,
    orders,
    master,
    settings,
    stock_detail,
    summary,
)
from app.routes.pages.common import _prev_trading_date  # noqa: F401

__all__ = ["_prev_trading_date", "router"]

router = APIRouter()
for _mod in (
    dashboard,
    logs,
    summary,
    orders,
    master,
    ai_consultation,
    benefit_memos,
    settings,
    candidates,
    ai_screening,
    assets,
    expenses,
    asset_trend,
    stock_detail,
    component_catalog,
    data,
):
    router.include_router(_mod.router)
