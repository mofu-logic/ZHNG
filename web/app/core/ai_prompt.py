"""AI相談のプロンプト組み立て（Issue #420 で ai_consultation から分割）。

ベース指示・ツール案内・要望の橋渡し文と、メッセージ列の組み立てを
置く。実行や永続化は持たない。
"""

BASE_INSTRUCTION = (
    "あなたは株式の分析を支援するアシスタントです。"
    "回答はMarkdownで記述すること。"
    "渡されたスキル（分析の方法）と文脈（銘柄の事実）に基づいて回答し、"
    "文脈に無い事実を創作しないこと。"
    "必要な情報が不足し、取得を試みても得られない場合は、その旨と"
    "不足している情報を明示すること。"
    "その上で、手元の情報で言える範囲の暫定判断か、判断不能かを"
    "述べて回答を終えること。"
    "中途半端な推測で断定しないこと。"
)

TOOL_CARD_GUIDANCE = (
    "Webの情報を参照するツールについて: web_fetch で取得した大きな"
    "結果はアプリ側に保存され、モデルには本文の代わりに参照カードが"
    "返ります。カードには保存された結果のID・URL・タイトル・文字数と"
    "冒頭のプレビューが含まれます。本文が必要なときは、カードの"
    "result_id を指定して read_result ツールで本文を読み取ってください。"
    "回答に使う数値は、プレビューだけで判断せず、read_result で"
    "本文を確認してから使ってください。"
    "数値の計算は必ず calculate ツールを使って行ってください。"
    "計算ミスを防ぐため、回答の中で暗算や筆算の過程を書かないで"
    "ください。"
)

FINAL_RETRY_INSTRUCTION = (
    "ツールはもう使えません。"
    "これまでに集まった情報だけを使って、文章で回答してください。"
    "情報が不足する場合は、その旨と不足している情報を述べてください。"
)


REQUEST_BRIDGE = (
    "以下は今回の相談での追加要望です。"
    "分析はスキル（分析の方法）の手順を土台とし、"
    "追加要望の観点はその手順の中で重点的に扱ってください。"
)


def build_messages(skill_markdown, context, request):
    """ベース指示 → スキル本文 → 文脈 → 要望 の順に組み立てる。"""
    user_parts = [skill_markdown, context]
    if request and request.strip():
        body = request.strip()
        if skill_markdown:
            body = f"{REQUEST_BRIDGE}\n{body}"
        user_parts.append(f"## 要望\n{body}")
    return [
        {"role": "system", "content": BASE_INSTRUCTION},
        {"role": "user", "content": "\n\n".join(user_parts)},
    ]
