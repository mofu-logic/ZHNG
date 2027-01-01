"""AI相談の内蔵ツールの定義（OpenAI 標準 tools 形式）。

Issue #420 で ai_tools から分割。定義の正はここ1か所に置き、
実行側（ai_tools）とテキスト形式ツールコールの解釈
（ai_tool_call_text）はここから引く。
"""

TOOL_DEFINITIONS = [
    {
        "type": "function",
        "function": {
            "name": "web_search",
            "description": "Webを検索し、タイトル・URL・スニペットのリストを返す。",
            "parameters": {
                "type": "object",
                "properties": {
                    "query": {"type": "string", "description": "検索クエリ"},
                },
                "required": ["query"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "web_fetch",
            "description": (
                "WebページやPDFを取得し、本文テキストを返す"
                "（PDFはMarkdownへ変換される。動的表示ページでは"
                "描画取得し、ページ内リンク一覧を本文末尾に"
                "付記する）。"),
            "parameters": {
                "type": "object",
                "properties": {
                    "url": {"type": "string", "description": "取得するURL"},
                },
                "required": ["url"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "read_result",
            "description": (
                "web_fetch で保存された取得結果の本文を、"
                "読み取り位置を指定して分割して読み取る。"),
            "parameters": {
                "type": "object",
                "properties": {
                    "result_id": {
                        "type": "integer",
                        "description": "参照カードに示された結果ID"},
                    "offset": {
                        "type": "integer",
                        "description": "読み取り開始位置（0始まり）"},
                },
                "required": ["result_id"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "get_jgb_10y_yield",
            "description": (
                "財務省「国債金利情報」から日本国債10年利回りの"
                "最新値と基準日を取得する。引数はない。"),
            "parameters": {
                "type": "object",
                "properties": {},
                "required": [],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "get_edinet_financial_series",
            "description": (
                "EDINETの開示書類（有価証券報告書・半期報告書）から"
                "抽出した財務系列（営業CF・投資CF・財務CF・設備投資・"
                "減価償却費・売上高・営業利益・純利益・現金・純資産・"
                "株主資本・配当金支払額・有利子負債・総資産・"
                "EPS（1株当たり当期純利益）・希薄化後EPS・"
                "発行済株式総数（自己株式を含む）、"
                "損益・貸借・キャッシュフローの内訳、最大10年分＋直近の中間期。単位は百万円、"
                "EPSは円、発行済株式総数は株）と、"
                "セグメント別外部売上（直近2年度、構成比つき）と、配当履歴（1株配当の年次系列、最大14年分、"
                "年間配当は特別配当込み、中間配当つき、単位は円）と、"
                "定性情報（配当政策・事業の内容・大株主・所有者別状況・経営方針・中期計画・事業等のリスク・MD&A・サステナビリティ・コーポレート・ガバナンス・関係会社の状況・設備投資等の概要・研究開発・重要な契約・後発事象・従業員・政策保有株式・役員報酬・監査報酬・社外役員・借入金・社債明細・主要顧客・GHG排出量、最新有報分）を"
                "銘柄コードで取得する。日本基準・IFRSに対応し、"
                "期間ごとに会計基準を明示する。"),
            "parameters": {
                "type": "object",
                "properties": {
                    "stock_code": {
                        "type": "string",
                        "description": "銘柄コード（英数字4文字）"},
                },
                "required": ["stock_code"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "search_edinet_documents",
            "description": (
                "対象銘柄の蓄積済みEDINET書類（別書類種別23種）の"
                "行を、項目名・要素ID・値への部分一致で検索する。"
                "空白区切り複数語は同じ行に対するAND。提出日の"
                "新しい順に最大10書類、各書類最大5行、値の抜粋は"
                "300字まで。doc_type_code で種別を絞れる。"),
            "parameters": {
                "type": "object",
                "properties": {
                    "stock_code": {
                        "type": "string",
                        "description": "銘柄コード（英数字4文字）"},
                    "query": {
                        "type": "string",
                        "description": "検索語（空白区切りで複数語AND）"},
                    "doc_type_code": {
                        "type": "string",
                        "description": "書類種別コード（任意）"},
                },
                "required": ["stock_code", "query"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "get_edinet_document",
            "description": (
                "対象銘柄の蓄積済みEDINET書類を書類IDで取得し、"
                "メタ情報と本文を offset から最大8000字返す。"
                "続きは返された次のoffsetを指定して読む。"
                "蓄積されていない書類は状態と理由を返す。"),
            "parameters": {
                "type": "object",
                "properties": {
                    "stock_code": {
                        "type": "string",
                        "description": "銘柄コード（英数字4文字）"},
                    "doc_id": {
                        "type": "string",
                        "description": "書類ID（蓄積書類索引の書類ID）"},
                    "offset": {
                        "type": "integer",
                        "description": "本文の読み取り開始位置"
                                       "（0始まり、任意）"},
                },
                "required": ["stock_code", "doc_id"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "calculate",
            "description": (
                "計算式を安全に計算し、結果を返す。四則演算・括弧・"
                "べき乗と sqrt / abs / min / max / pow の数学関数が"
                "使える。"),
            "parameters": {
                "type": "object",
                "properties": {
                    "expression": {
                        "type": "string",
                        "description": "計算式",
                    },
                },
                "required": ["expression"],
            },
        },
    },
]

# 最終フェーズ（通常のツール往復上限の到達後）に渡す定義。
# 定義の正は TOOL_DEFINITIONS の1か所だけに保ち、ここでは
# calculate の定義だけを選び出す。
CALCULATE_TOOL_DEFINITIONS = [
    definition for definition in TOOL_DEFINITIONS
    if definition["function"]["name"] == "calculate"
]

