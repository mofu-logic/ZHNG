"""アプリ全体で使う設定と定数。

環境変数と標準ライブラリのみに依存する。DB や HTTP には依存しない。

DATABASE_URL は main.py にあったときと同じくモジュール import 時に
環境変数から読む。テストは conftest.py が環境変数を設定してから
app.main（経由でこのモジュール）を import するため、前提は崩れない。
"""

import os
from zoneinfo import ZoneInfo

DATABASE_URL = os.environ["DATABASE_URL"]

JST = ZoneInfo("Asia/Tokyo")

# 約定状態の語彙は「注文中／一部約定／約定済」の3つに統一する。
TRADE_STATUSES = ("注文中", "一部約定", "約定済")

# 口座区分の許可リストは「特定／NISA／普通」の3つに統一する。
# API の検証、画面の選択肢、CSV インポートの検証、DB のチェック
# 制約はすべてこの定義に一致させる（値の「正」はここだけ）。
ACCOUNT_TYPES = ("特定", "NISA", "普通")

# 業種別比率グラフのカテゴリ色10色（DESIGN.md 第7節のパレット）。
# 画面側はこの順に割り当て、グラフ側で独自の色を持たない。
INDUSTRY_PALETTE = (
    "#20304d", "#38557f", "#4a7fb5", "#7ba7cc", "#2e8b8b",
    "#66a03c", "#d99a2b", "#b0562f", "#7a5fa0", "#71809a",
)
