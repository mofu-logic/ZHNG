"""AI相談のプロンプト組み立て（Issue #420 で ai_consultation から分割）。

固定system・ツール案内・要望の橋渡し文と、メッセージ列の組み立てを
置く。実行や永続化は持たない。
"""

# system の基本姿勢はアプリ固定（Issue #472）。接続ごとの
# プロンプトは廃止した。既存の列は残すが使わない。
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
    "スキルの手順で分析し、その結果をもとに追加の要望への"
    "見解を述べてください。"
)


def build_messages(skill_markdown, context, request):
    """固定system → スキル本文 → 文脈 → 要望 の順に組み立てる。"""
    user_parts = [skill_markdown, context]
    if request and request.strip():
        body = request.strip()
        if skill_markdown:
            body = f"{REQUEST_BRIDGE}\n{body}"
        user_parts.append(f"## 要望\n{body}")
    return [
        {"role": "system",
         "content": BASE_INSTRUCTION},
        {"role": "user", "content": "\n\n".join(user_parts)},
    ]


# フェーズ分離（Issue #407）の固定指示。設定画面では編集できない。
# 各フェーズの user 入力は「前提＋今やる作業＋作業に必要な情報」
# の順に分ける（Issue #472 続き）。前提は目的を先に置き、次に
# 段階の進め方と今の段階を示す。system は共通の基本姿勢だけとし、
# フェーズ役割の文は「今やる作業」に置いて重複をなくす。ツール
# 案内は使うフェーズの「今やる作業」に置く。スキルは全文を
# 「作業に必要な情報」に置く。

COMMON_SYSTEM = (
    "あなたは株式の分析を支援するアシスタントです。\n"
    "渡されたスキル（分析の方法）と文脈（銘柄の事実）に基づいて"
    "作業し、文脈に無い事実を創作しないこと。\n"
    "中途半端な推測で断定しないこと。"
)

_PHASE_PREMISES = {
    "planning": (
        "目的は、スキルから分析の目的を抽出して、後の収集・計算・"
        "執筆が迷わず進められる計画を作ることです。分析は、計画・"
        "収集・計算・執筆の段階に分けて進め、今は計画の段階です。"
    ),
    "collecting": (
        "目的は、計画の「調べること」に沿って、判断に必要な事実を"
        "出典付きで集めることです。分析は、計画・収集・計算・執筆"
        "の段階に分けて進め、今は収集の段階です。"
    ),
    "calculating": (
        "目的は、計画の「計算すること」に沿って、必要な計算を"
        "すべて calculate ツールで行い、結果を列挙することです。"
        "分析は、計画・収集・計算・執筆の段階に分けて進め、今は"
        "計算の段階です。"
    ),
    "writing": (
        "目的は、スキルの手順で分析を執筆し、執筆した結果をもとに、"
        "追加の要望への見解を述べることです。分析は、計画・収集・"
        "計算・執筆の段階に分けて進め、今は執筆の段階です。"
    ),
}

PLAN_INSTRUCTION = (
    "計画だけを列挙してください。情報を調べたり、計算したり、"
    "判断や結論を述べたりしないでください。後ろに示すスキル"
    "（分析の方法）と文脈と追加の要望に基づいて、まずスキルの"
    "目的を1行で示し、次に次の3つを見出しごとに箇条書きで"
    "列挙してください。"
    "（1）調べること（最大8件）：判断に必要な事実と、その入手先の見当。"
    "（2）計算すること（最大8件）：必要な計算と、使う数値。"
    "（3）ゴールとする条件（最大5件）：何が揃えば判断でき、"
    "追加の要望に答えられるか。"
    "文脈で既に分かっていることは調べることに含めないでください。"
    "各項目は1行で60字以内とし、計画全体で1,000字以内に"
    "収めてください。上限を超えそうな場合は、判断への影響が"
    "大きいものだけに絞ってください。"
    "前置き・説明・結論は書かず、目的の1行と見出しと箇条書き"
    "だけにしてください。"
)

_COLLECT_INSTRUCTION = (
    "計画の「調べること」に沿って、必要な情報を集めてください。"
    "最終回答は書かないでください。"
    "集め終わったら、計画の調査項目ごとに、得られた事実と"
    "出典を列挙してください。得られなかった項目は、不足として"
    "明示してください。推測で補わないでください。"
)

_CALCULATE_INSTRUCTION = (
    "計画の「計算すること」と、これまでに集めた数値を使って、"
    "必要な計算をすべて calculate ツールで行い、結果を列挙して"
    "ください。暗算や筆算はしないでください。最終回答は書かない"
    "でください。"
    "計画の計算項目ごとに結果を示し、計算できなかった項目は"
    "理由を明示してください。計算が不要な項目は、その理由を"
    "明示してください。"
)

_WRITE_INSTRUCTION = (
    "計画と収集結果と計算結果を踏まえて、最終回答を書いて"
    "ください。ツールはもう使えません。回答はMarkdownで記述し、"
    "スキルの出力形式に沿って書いてください。"
    "書く前に、計画のゴールとする条件が揃っているかを確認"
    "してください。揃っていない条件がある場合は、不足して"
    "いる情報を明示した上で、手元の情報で言える範囲の"
    "暫定判断か、判断不能かを述べてください。"
    "計算結果の数値は、列挙された結果のとおりに使ってください。"
)


def _phase_task(phase, tools_enabled=True):
    task = {
        "planning": PLAN_INSTRUCTION,
        "collecting": _COLLECT_INSTRUCTION,
        "calculating": _CALCULATE_INSTRUCTION,
        "writing": _WRITE_INSTRUCTION,
    }[phase]
    if phase == "collecting" and tools_enabled:
        task += "\n\n" + TOOL_CARD_GUIDANCE
    elif phase == "calculating":
        task += "\n\n" + CALCULATE_GUIDANCE
    return task


def build_phase_messages(phase, skill_markdown, context, request,
                         *, plan=None, collected=None,
                         calculation_text=None, tools_enabled=True):
    """フェーズごとに文脈を新しく組み立てる（Issue #472）。

    会話履歴は積まず、成果物（計画・収集結果・計算結果）は
    必要なフェーズにだけ見せる。スキルは全文を渡す。user 入力は
    「前提＋今やる作業＋作業に必要な情報」の順とし、system は
    共通の基本姿勢だけとする。
    """
    info = [f"#### スキル\n\n{skill_markdown}"]
    if phase in ("planning", "collecting", "writing"):
        info.append(f"#### 文脈\n\n{context}")
    if phase in ("planning", "writing") and request and request.strip():
        info.append(f"#### 追加の要望\n\n{request.strip()}")
    if plan is not None:
        info.append(f"#### 計画\n\n{plan}")
    if collected is not None:
        info.append(f"#### 収集結果\n\n{collected}")
    if calculation_text is not None:
        info.append(f"#### 計算結果\n\n{calculation_text}")
    user = "\n\n".join([
        f"### 前提\n\n{_PHASE_PREMISES[phase]}",
        f"### 今やる作業\n\n{_phase_task(phase, tools_enabled)}",
        "### 作業に必要な情報\n\n" + "\n\n".join(p for p in info if p),
    ])
    return [
        {"role": "system", "content": COMMON_SYSTEM},
        {"role": "user", "content": user},
    ]
