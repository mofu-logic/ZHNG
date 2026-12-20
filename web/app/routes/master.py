"""マスタ系ルートの入口（/api/v1 の dividend-benefits /
stock-judgments / benefit-memos / settings / candidates / brokers）。

関心事ごとの実体は分割先モジュールに置く（Issue #441）。
- 配当・優待マスタ: master_benefits.py
- 銘柄判断: master_judgments.py
- 優待メモ: master_benefit_memos.py
- 設定: master_settings.py
- 購入候補・銘柄コード解決: master_candidates.py
- 証券会社: master_brokers.py

このモジュールは分割先 router の組み立て（元の登録順のまま）を持つ。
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

_benefits_router = master_benefits.make_router()
_candidates_router = master_candidates.make_router()

router = APIRouter()
router.include_router(_benefits_router)
router.include_router(master_judgments.router)
router.include_router(master_benefit_memos.router)
router.include_router(master_settings.router)
router.include_router(_candidates_router)
router.include_router(master_brokers.router)
