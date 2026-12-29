"""AI相談のプロンプト組み立て（Issue #420 で ai_consultation から分割）。

固定system・ツール案内・要望の橋渡し文と、メッセージ列の組み立てを
置く。実行や永続化は持たない。
"""

from app.core.ai_settings import strip_skill_frontmatter

# system の基本姿勢はアプリ固定（Issue #472）。接続ごとの
# プロンプトは廃止した。既存の列は残すが使わない。
# 文脈へ相談開始時に数値を足す（Issue #472）ため、文脈にある
# 数値は探し直さず、不足しているものだけを調べるよう伝える。
# 固定systemとツール案内の両方に置く。
CONTEXT_VALUES_INSTRUCTION = (
    "文脈にある数値はそれを使い、探し直さないこと。"
    "不足している情報だけを調べること。"
)

BASE_INSTRUCTION = (
    "あなたは株式の分析を支援するアシスタントです。\n"
    "回答はMarkdownで記述すること。\n"
    "渡されたスキル（分析の方法）と文脈（銘柄の事実）に基づいて回答し、"
    "文脈に無い事実を創作しないこと。\n"
    + CONTEXT_VALUES_INSTRUCTION + "\n"
    "必要な情報が不足し、取得を試みても得られない場合は、その旨と"
    "不足している情報を明示すること。\n"
    "その上で、手元の情報で言える範囲の暫定判断か、判断不能かを"
    "述べて回答を終えること。\n"
    "中途半端な推測で断定しないこと。"
)

_WEB_TOOL_GUIDANCE = (
    "Webの情報を参照するツールについて: web_fetch で取得した大きな"
    "結果はアプリ側に保存され、モデルには本文の代わりに参照カードが"
    "返ります。カードには保存された結果のID・URL・タイトル・文字数と"
    "冒頭のプレビューが含まれます。本文が必要なときは、カードの"
    "result_id を指定して read_result ツールで本文を読み取ってください。"
    "回答に使う数値は、プレビューだけで判断せず、read_result で"
    "本文を確認してから使ってください。"
    "文脈にある数値はそれを使い、探し直さないでください。"
    "Web検索は、文脈に無い定性情報と、文脈で不足している情報"
    "だけを調べるために使ってください。"
    "日本国債10年利回りが文脈に無く不足している場合だけ、"
    "推測せず get_jgb_10y_yield ツールで最新値を"
    "取得してください。"
    "財務系列（キャッシュフロー・設備投資・減価償却費・売上高・"
    "営業利益・純利益・現金・純資産・株主資本・配当金支払額・"
    "有利子負債・総資産・EPS（1株当たり当期純利益）・希薄化後EPS・"
    "発行済株式総数（自己株式を含む）・"
    "配当履歴（1株配当の年次系列、年間配当は特別配当込み）・"
    "定性情報（配当政策・事業の内容・大株主・所有者別状況・"
    "経営方針・中期計画、最新有報分））が"
    "文脈に無く不足している"
    "場合だけ、推測せず "
    "get_edinet_financial_series ツールに銘柄コードを指定して、"
    "EDINETの開示書類から抽出した財務系列を取得してください。"
    "「準備中」「更新中」や対応できない会計基準などの理由が"
    "返った場合は、"
    "不足として明示し、推測で補わないでください。"
)

# calculate の案内。ツール案内の一部として付ける。
CALCULATE_GUIDANCE = (
    "数値の計算は必ず calculate ツールを使って行ってください。"
    "暗算せず、式を立てて calculate に渡してください。"
    "計算ミスを防ぐため、回答の中で暗算や筆算の過程を書かないで"
    "ください。"
)

TOOL_CARD_GUIDANCE = _WEB_TOOL_GUIDANCE + CALCULATE_GUIDANCE

# 最終再送（Issue #546）の指示。調査系ツールは止めたまま、
# calculate だけは使えることを明示する。
FINAL_RETRY_INSTRUCTION = (
    "calculate 以外のツールはもう使えません。"
    "数値の計算が必要な場合は calculate だけを使ってください。"
    "これまでに集まった情報だけを使って、文章で回答してください。"
    "情報が不足する場合は、その旨と不足している情報を述べてください。"
)

# 前置きだけの応答を契機とする再送で、続きを書かせる指示。
# 最終回答は前置きと続きを合わせたものになるため、前置きの
# 繰り返しは求めない。
FINAL_RETRY_CONTINUATION_INSTRUCTION = (
    "先ほどの前置きの続きを、最後まで文章で書いてください。"
    "前置きを繰り返さず、続きから書いてください。"
)


REQUEST_BRIDGE = (
    "以下は今回の相談での追加要望です。"
    "スキルの手順で分析し、その結果をもとに追加の要望への"
    "見解を述べてください。"
)


def build_messages(skill_markdown, context, request):
    """固定system → スキル本文 → 文脈 → 要望 の順に組み立てる。

    スキルのフロントマター（人間がスキルを選ぶための name／
    description）はモデルへ渡さず、本文だけを渡す（Issue #830）。
    """
    skill_body = strip_skill_frontmatter(skill_markdown)
    user_parts = [skill_body, context]
    if request and request.strip():
        body = request.strip()
        if skill_body and skill_body.strip():
            body = f"{REQUEST_BRIDGE}\n{body}"
        user_parts.append(f"## 要望\n{body}")
    return [
        {"role": "system",
         "content": BASE_INSTRUCTION},
        {"role": "user", "content": "\n\n".join(user_parts)},
    ]
