"""マスタ系ルートの入口（/api/v1 の dividend-benefits /
stock-judgments / benefit-memos / settings / candidates / brokers）。

関心事ごとの実体は分割先モジュールに置く（Issue #441）。
- 配当・優待マスタ: master_benefits.py
- 銘柄判断: master_judgments.py
- 優待メモ: master_benefit_memos.py
- 設定: master_settings.py
- 購入候補・銘柄コード解決: master_candidates.py
- 証券会社: master_brokers.py

このモジュールは分割先 router の組み立て（元の登録順のまま）と、
従来の app.routes.master 経由の import（main.py の再エクスポート）の
入口を持つ。候補・マスタ登録の株価取得 fetch_one_quote はここが
所有し、テストが差し替える接点として分割先へ getter で渡す。
"""
from fastapi import APIRouter

from app.routes import (
    master_benefit_memos,
    master_benefits,
    master_brokers,
    master_candidates,
    master_judgments,
    master_settings,
)
from app.routes.master_benefit_memos import (
    api_benefit_memos_list as api_benefit_memos_list,
    api_benefit_memos_update as api_benefit_memos_update,
)
from app.routes.master_brokers import (
    _broker_out as _broker_out,
    _raise_broker_duplicate as _raise_broker_duplicate,
    _raise_broker_not_found as _raise_broker_not_found,
    api_brokers_create as api_brokers_create,
    api_brokers_delete as api_brokers_delete,
    api_brokers_list as api_brokers_list,
    api_brokers_rename as api_brokers_rename,
)
from app.routes.master_candidates import (
    _guard_candidate_price as _guard_candidate_price,
    _price_or_prev_close as _price_or_prev_close,
)
from app.routes.master_judgments import (
    api_stock_judgments_update as api_stock_judgments_update,
)
from app.routes.master_settings import (
    api_settings_get as api_settings_get,
    api_settings_update as api_settings_update,
)
from app.stock_resolve import fetch_one_quote

_benefits_router = master_benefits.make_router(
    get_fetch_one_quote=lambda: fetch_one_quote)
_candidates_router = master_candidates.make_router(
    get_fetch_one_quote=lambda: fetch_one_quote)


def _endpoint(router, name):
    """make_router で組み立てたハンドラを名前で引く（再エクスポート用）。"""
    return next(
        route.endpoint for route in router.routes
        if getattr(route, "endpoint", None) is not None
        and route.endpoint.__name__ == name)


api_benefits_list = _endpoint(_benefits_router, "api_benefits_list")
api_benefits_get = _endpoint(_benefits_router, "api_benefits_get")
api_benefits_create = _endpoint(_benefits_router, "api_benefits_create")
api_benefits_update = _endpoint(_benefits_router, "api_benefits_update")
api_benefits_delete = _endpoint(_benefits_router, "api_benefits_delete")
api_candidates_update = _endpoint(
    _candidates_router, "api_candidates_update")
api_candidates_list = _endpoint(_candidates_router, "api_candidates_list")
api_stocks_resolve = _endpoint(_candidates_router, "api_stocks_resolve")
api_candidates_preview = _endpoint(
    _candidates_router, "api_candidates_preview")
api_candidates_create = _endpoint(
    _candidates_router, "api_candidates_create")
api_candidates_delete = _endpoint(
    _candidates_router, "api_candidates_delete")

router = APIRouter()
router.include_router(_benefits_router)
router.include_router(master_judgments.router)
router.include_router(master_benefit_memos.router)
router.include_router(master_settings.router)
router.include_router(_candidates_router)
router.include_router(master_brokers.router)
