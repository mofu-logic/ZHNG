"""AI相談のプロンプト組み立て（Issue #420 で ai_consultation から分割）。

ベース指示・ツール案内・要望の橋渡し文と、メッセージ列の組み立てを
置く。実行や永続化は持たない。
"""

# 利用者向け呼称は「プロンプト」（Issue #425）。内部名は
# base_instruction のまま。既定文は文ごとに改行を入れる（文言は
# 改行追加前と同一）。
BASE_INSTRUCTION = (
    "あなたは株式の分析を支援するアシスタントです。\n"
    "回答はMarkdownで記述すること。\n"
    "渡されたスキル（分析の方法）と文脈（銘柄の事実）に基づいて回答し、"
    "文脈に無い事実を創作しないこと。\n"
    "必要な情報が不足し、取得を試みても得られない場合は、その旨と"
    "不足している情報を明示すること。\n"
    "その上で、手元の情報で言える範囲の暫定判断か、判断不能かを"
    "述べて回答を終えること。\n"
    "中途半端な推測で断定しないこと。"
)

# Issue #425 以前の既定文（改行なし）。この文で保存された既存接続を
# 「編集済み」と誤判定しないよう、未設定と同等に扱う。
_OLD_BASE_INSTRUCTION = BASE_INSTRUCTION.replace("\n", "")


def normalize_base_instruction(value):
    """接続に保存するプロンプトを決める。

    空欄・空白のみと、既定文（旧既定文を含む）のままの文は
    未設定（None）とする。既定文の更新に追従させるため。
    """
    stripped = value.strip() if value else ""
    if not stripped or stripped in (
            BASE_INSTRUCTION, _OLD_BASE_INSTRUCTION):
        return None
    return value


def effective_base_instruction(value):
    """実際に使うプロンプト。未設定なら既定文を返す。"""
    return normalize_base_instruction(value) or BASE_INSTRUCTION


_WEB_TOOL_GUIDANCE = (
    "Webの情報を参照するツールについて: web_fetch で取得した大きな"
    "結果はアプリ側に保存され、モデルには本文の代わりに参照カードが"
    "返ります。カードには保存された結果のID・URL・タイトル・文字数と"
    "冒頭のプレビューが含まれます。本文が必要なときは、カードの"
    "result_id を指定して read_result ツールで本文を読み取ってください。"
    "回答に使う数値は、プレビューだけで判断せず、read_result で"
    "本文を確認してから使ってください。"
    "日本国債10年利回りが必要なときは、推測せず "
    "get_jgb_10y_yield ツールで最新値を取得してください。"
    "財務系列（キャッシュフロー・設備投資・減価償却費・売上高・"
    "営業利益・純利益・現金・純資産・株主資本・配当金支払額・"
    "有利子負債）が必要なときは、推測せず "
    "get_edinet_financial_series ツールに銘柄コードを指定して、"
    "EDINETの開示書類から抽出した財務系列を取得してください。"
    "「準備中」「更新中」や対応できない会計基準などの理由が"
    "返った場合は、"
    "不足として明示し、推測で補わないでください。"
)

# calculate の案内だけを切り出したもの。フェーズ分離で Web 参照が
# 無効でも計算フェーズでは calculate を使うため、その場合は
# Web 参照の案内を含めずにこれだけを付ける（Issue #407）。
CALCULATE_GUIDANCE = (
    "数値の計算は必ず calculate ツールを使って行ってください。"
    "計算ミスを防ぐため、回答の中で暗算や筆算の過程を書かないで"
    "ください。"
)

TOOL_CARD_GUIDANCE = _WEB_TOOL_GUIDANCE + CALCULATE_GUIDANCE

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


def build_messages(skill_markdown, context, request,
                   base_instruction=None):
    """ベース指示 → スキル本文 → 文脈 → 要望 の順に組み立てる。

    base_instruction は接続ごとの編集値（Issue #424）。空欄なら
    既定文を使う。
    """
    user_parts = [skill_markdown, context]
    if request and request.strip():
        body = request.strip()
        if skill_markdown:
            body = f"{REQUEST_BRIDGE}\n{body}"
        user_parts.append(f"## 要望\n{body}")
    return [
        {"role": "system",
         "content": effective_base_instruction(base_instruction)},
        {"role": "user", "content": "\n\n".join(user_parts)},
    ]


# フェーズ分離（Issue #407）の固定指示。設定画面では編集できない。
# スキルとプロンプトは全フェーズに効き、これらはその後ろに付く。

PLAN_INSTRUCTION = (
    "これから相談を、計画・収集・計算・執筆の段階に分けて進めます。"
    "今は計画の段階です。まだ情報を調べたり、最終回答を書いたり"
    "しないでください。スキル（分析の方法）と文脈と要望に基づいて、"
    "次の3つを列挙してください。"
    "（1）調べること：判断に必要な事実と、その入手先の見当。"
    "（2）計算すること：必要な計算と、使う数値。"
    "（3）ゴールとする条件：何が揃えば判断できるか。"
    "文脈で既に分かっていることは調べることに含めないでください。"
)


def collect_instruction(plan):
    """収集フェーズの指示。計画の調査項目がゲートになる。"""
    return (
        "次は収集の段階です。次の計画の「調べること」に沿って、"
        "必要な情報を集めてください。まだ最終回答は書かないで"
        "ください。\n\n## 計画\n" + plan + "\n\n"
        "集め終わったら、計画の調査項目ごとに、得られた事実と"
        "出典を列挙してください。得られなかった項目は、不足として"
        "明示してください。推測で補わないでください。"
    )


def calculate_instruction(plan):
    """計算フェーズの指示。計画の計算項目がゲートになる。"""
    return (
        "次は計算の段階です。次の計画の「計算すること」と、これまで"
        "に集めた数値を使って、必要な計算をすべて calculate "
        "ツールで行い、結果を列挙してください。暗算や筆算は"
        "しないでください。まだ最終回答は書かないでください。"
        "\n\n## 計画\n" + plan + "\n\n"
        "計画の計算項目ごとに結果を示し、計算できなかった項目は"
        "理由を明示してください。計算が不要な項目は、その理由を"
        "明示してください。"
    )


def write_instruction(plan, calculation_text):
    """執筆フェーズの指示。計画のゴール条件がゲートになる。"""
    return (
        "最後は執筆の段階です。次の計画と計算結果を踏まえて、"
        "最終回答を書いてください。ツールはもう使えません。"
        "\n\n## 計画\n" + plan
        + "\n\n## 計算結果\n" + calculation_text + "\n\n"
        "書く前に、計画のゴールとする条件が揃っているかを確認"
        "してください。揃っていない条件がある場合は、不足して"
        "いる情報を明示した上で、手元の情報で言える範囲の"
        "暫定判断か、判断不能かを述べてください。"
        "計算結果の数値は、列挙された結果のとおりに使ってください。"
    )
