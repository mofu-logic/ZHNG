"""アプリ全体で使う設定と定数。

環境変数と標準ライブラリのみに依存する。DB や HTTP には依存しない。

DATABASE_URL は main.py にあったときと同じくモジュール import 時に
環境変数から読む。テストは conftest.py が環境変数を設定してから
app.main（経由でこのモジュール）を import するため、前提は崩れない。
"""

import os

from app.timezones import JST  # noqa: F401  (既存の import 経路を保つ)

__all__ = [
    "ACCOUNT_TYPES", "BENEFIT_APPLICATION_STATUSES", "BENEFIT_STATUSES",
    "DISTRIBUTION_COURSES",
    "BENEFIT_TYPES", "DATABASE_URL", "ETF_INDUSTRY", "HTTP_USER_AGENT",
    "INDUSTRY_ALIASES", "INDUSTRY_PALETTE", "JST", "REIT_INDUSTRY",
    "TRADE_STATUSES", "TSE_INDUSTRIES", "UNCLASSIFIED_INDUSTRY",
]

DATABASE_URL = os.environ["DATABASE_URL"]

# 外部取得（他取引所の日報PDF・内閣府の祝日CSV）で共用する
# User-Agent。取得元ごとに変えず、ここを唯一の正とする。
HTTP_USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36 Edg/131.0.0.0"
)

# 約定状態の語彙は「注文中／一部約定／約定済」の3つに統一する。
TRADE_STATUSES = ("注文中", "一部約定", "約定済")

# 株式の口座区分の許可リストは「特定／NISA／NISA 成長枠／
# NISA つみたて枠／普通」に統一する（Issue #653 補足。
# 「NISA」は従来の保有のために残す）。株式側の API の検証、
# 画面の選択肢、CSV インポートの検証、DB のチェック制約は
# すべてこの定義に一致させる（値の「正」はここだけ）。
# 投資信託の口座区分は証券会社の記載そのままの文字列で保持し
# （Issue #659）、この許可リストでは弾かない。投資信託の
# 追加・編集フォームでは、この並びを既知の値の候補として
# 提示するだけに使う。
ACCOUNT_TYPES = (
    "特定", "NISA", "NISA 成長枠", "NISA つみたて枠", "普通")

# 投資信託の分配金の取扱いの許可リスト（Issue #653 補足3）。
# 同じファンド×証券会社×口座区分でも取扱いが違えば別レコード。
# 値の「正」はここだけに置く。
DISTRIBUTION_COURSES = ("受取", "再投資")

# 優待ステータスの許可リストは「未設定／なし／あり／廃止」の4つに
# 統一する。口座区分と同じく、値の「正」はここだけに置く。
BENEFIT_STATUSES = ("未設定", "なし", "あり", "廃止")

# 優待メモの型と申込状態の許可リスト（Issue #625）。未設定は
# NULL で表し、許可リストには入れない。
BENEFIT_TYPES = ("自動送付型", "申込型")
BENEFIT_APPLICATION_STATUSES = ("未申込", "配達待ち", "到着済")

# 業種別比率グラフのカテゴリ色10色。値と並びの正は DESIGN.md
# フロントマターの chart-palette で、ここはその実装として追随する。
# 画面側はこの順に割り当て、グラフ側で独自の色を持たない。
INDUSTRY_PALETTE = (
    "#20304d", "#38557f", "#4a7fb5", "#7ba7cc", "#2e8b8b",
    "#66a03c", "#d99a2b", "#b0562f", "#7a5fa0", "#71809a",
)

# 業種の正規リスト：東証33業種の公式順。業種別比率グラフでは
# 色を順位ではなくこの並びの位置で固定し、パレットを位置順に
# 繰り返す。保有の顔ぶれが変わっても業種の色は変わらない。
TSE_INDUSTRIES = (
    "水産・農林業", "鉱業", "建設業", "食料品", "繊維製品",
    "パルプ・紙", "化学", "医薬品", "石油・石炭製品", "ゴム製品",
    "ガラス・土石製品", "鉄鋼", "非鉄金属", "金属製品", "機械",
    "電気機器", "輸送用機器", "精密機器", "その他製品", "電気・ガス業",
    "陸運業", "海運業", "空運業", "倉庫・運輸関連業", "情報・通信業",
    "卸売業", "小売業", "銀行業", "証券、商品先物取引業", "保険業",
    "その他金融業", "不動産業", "サービス業",
)

# REIT（投資法人）は東証の業種分類を持たないため、アプリ独自の
# 分類名として扱う。正規リストの直後（位置33）に固定枠を持つ。
REIT_INDUSTRY = "REIT"

# ETF（投資信託受益証券等）も東証の業種分類を持たないため、
# REIT と同じくアプリ独自の分類名として扱う（ADR 035）。
# 正規リストと REIT の直後（位置34）に固定枠を持つ。
ETF_INDUSTRY = "ETF"

# 業種が未取得の銘柄をまとめる分類名。正規リストの最後に置く。
UNCLASSIFIED_INDUSTRY = "未分類"

# 取得した業種名の揺れを東証の正式名に統一する対応表。
# 「REIT銘柄一覧」は取引所の業種ではなく REIT に付く値のため、
# 独自分類の「REIT」に置き換える。対応表に無い値はそのまま使う。
INDUSTRY_ALIASES = {
    "情報・通信": "情報・通信業",
    "証券業": "証券、商品先物取引業",
    "証券･商品先物取引業": "証券、商品先物取引業",
    "証券・商品先物取引業": "証券、商品先物取引業",
    "REIT銘柄一覧": REIT_INDUSTRY,
}
