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
    "スキルの手順で分析し、その結果をもとに追加の要望への"
    "見解を述べてください。"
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
# スキルは全フェーズに効き、これらはその後ろに付く。プロンプトと
# ツール案内は計画フェーズでは計画専用の system に差し替える
# （Issue #466）。計画フェーズではツールを使えず、最終回答も
# 書かないため、「暫定判断か判断不能かを述べて回答を終える」
# 「計算は必ず calculate ツールで」のような指示と衝突し、生成が
# 長引く原因になるためである。収集以降では元の system に戻す。

PLAN_SYSTEM_INSTRUCTION = (
    "あなたは株式の分析を支援するアシスタントです。\n"
    "今は分析の計画を立てる段階です。"
    "渡されたスキル（分析の方法）と文脈（銘柄の事実）と要望に基づいて、"
    "計画だけを列挙してください。\n"
    "文脈に無い事実を創作しないでください。\n"
    "情報を調べたり、計算したり、判断や結論を述べたり"
    "しないでください。"
)

PLAN_INSTRUCTION = (
    "これから相談を、計画・収集・計算・執筆の段階に分けて進めます。"
    "今は計画の段階です。まだ情報を調べたり、最終回答を書いたり"
    "しないでください。スキル（分析の方法）と文脈と要望に基づいて、"
    "次の3つを見出しごとに箇条書きで列挙してください。"
    "（1）調べること（最大8件）：判断に必要な事実と、その入手先の見当。"
    "（2）計算すること（最大8件）：必要な計算と、使う数値。"
    "（3）ゴールとする条件（最大5件）：何が揃えば判断でき、"
    "追加の要望に答えられるか。"
    "文脈で既に分かっていることは調べることに含めないでください。"
    "各項目は1行で60字以内とし、計画全体で1,000字以内に"
    "収めてください。上限を超えそうな場合は、判断への影響が"
    "大きいものだけに絞ってください。"
    "前置き・説明・結論は書かず、見出しと箇条書きだけに"
    "してください。"
)


def collect_instruction(plan=None):
    """収集フェーズの指示。計画の調査項目がゲートになる。"""
    return (
        "次は収集の段階です。計画の「調べること」に沿って、"
        "必要な情報を集めてください。まだ最終回答は書かないで"
        "ください。" + (f"\n\n## 計画\n{plan}\n\n" if plan else "")
        + "集め終わったら、計画の調査項目ごとに、得られた事実と"
        "出典を列挙してください。得られなかった項目は、不足として"
        "明示してください。推測で補わないでください。"
    )


def calculate_instruction(plan=None):
    """計算フェーズの指示。計画の計算項目がゲートになる。"""
    return (
        "次は計算の段階です。次の計画の「計算すること」と、これまで"
        "に集めた数値を使って、必要な計算をすべて calculate "
        "ツールで行い、結果を列挙してください。暗算や筆算は"
        "しないでください。まだ最終回答は書かないでください。"
        + (f"\n\n## 計画\n{plan}\n\n" if plan else "")
        + "計画の計算項目ごとに結果を示し、計算できなかった項目は"
        "理由を明示してください。計算が不要な項目は、その理由を"
        "明示してください。"
    )


def write_instruction(plan=None, calculation_text=None):
    """執筆フェーズの指示。計画のゴール条件がゲートになる。"""
    return (
        "最後は執筆の段階です。計画と収集結果と計算結果を"
        "踏まえて、最終回答を書いてください。ツールはもう"
        "使えません。"
        + (f"\n\n## 計画\n{plan}" if plan else "")
        + (f"\n\n## 計算結果\n{calculation_text}"
           if calculation_text else "") + "\n\n"
        + "書く前に、計画のゴールとする条件が揃っているかを確認"
        "してください。揃っていない条件がある場合は、不足して"
        "いる情報を明示した上で、手元の情報で言える範囲の"
        "暫定判断か、判断不能かを述べてください。"
        "計算結果の数値は、列挙された結果のとおりに使ってください。"
    )


# フェーズ別 system（Issue #472）。共通の基本姿勢にフェーズの
# 役割を重ね、ツール案内は必要なフェーズだけに付ける。
_COMMON_SYSTEM = (
    "あなたは株式の分析を支援するアシスタントです。\n"
    "渡されたスキル（分析の方法）と文脈（銘柄の事実）に基づいて"
    "作業し、文脈に無い事実を創作しないこと。\n"
    "中途半端な推測で断定しないこと。"
)

_PHASE_ROLES = {
    "planning": (
        "今は分析の計画を立てる段階です。計画だけを列挙して"
        "ください。情報を調べたり、計算したり、判断や結論を"
        "述べたりしないでください。"
    ),
    "collecting": (
        "今は情報を集める段階です。計画に沿って集め、得られた"
        "事実には出典を付け、得られなかった項目は不足として"
        "明示してください。最終回答は書かないでください。"
    ),
    "calculating": (
        "今は計算の段階です。必要な計算をすべて calculate "
        "ツールで行い、結果を列挙してください。暗算や筆算は"
        "しないでください。最終回答は書かないでください。"
    ),
    "writing": (
        "今は最終回答を書く段階です。回答はMarkdownで記述し、"
        "スキル分析の結果と計算結果をもとに、スキルの出力形式に"
        "沿って書き、追加の要望への見解を述べてください。"
        "必要な情報が不足する場合は、その旨と不足している情報を"
        "明示した上で、手元の情報で言える範囲の暫定判断か、"
        "判断不能かを述べて回答を終えてください。"
    ),
}


def phase_system(phase, tools_enabled=True):
    """フェーズ別の system 文を返す（Issue #472）。"""
    parts = [_COMMON_SYSTEM, _PHASE_ROLES[phase]]
    if phase == "collecting" and tools_enabled:
        parts.append(TOOL_CARD_GUIDANCE)
    elif phase == "calculating":
        parts.append(CALCULATE_GUIDANCE)
    return "\n".join(parts)


def build_phase_messages(phase, skill_markdown, context, request,
                         *, plan=None, collected=None,
                         calculation_text=None, tools_enabled=True):
    """フェーズごとに文脈を新しく組み立てる（Issue #472）。

    会話履歴は積まず、成果物（計画・収集結果・計算結果）は
    必要なフェーズにだけ見せる。スキルは全文を渡す。
    """
    parts = [skill_markdown]
    if phase in ("planning", "collecting", "writing"):
        parts.append(context)
    if phase in ("planning", "writing") and request and request.strip():
        body = request.strip()
        if skill_markdown:
            body = f"{REQUEST_BRIDGE}\n{body}"
        parts.append(f"## 要望\n{body}")
    if plan is not None:
        parts.append(f"## 計画\n{plan}")
    if collected is not None:
        parts.append(f"## 収集結果\n{collected}")
    if calculation_text is not None:
        parts.append(f"## 計算結果\n{calculation_text}")
    instruction = {
        "planning": PLAN_INSTRUCTION,
        "collecting": collect_instruction(),
        "calculating": calculate_instruction(),
        "writing": write_instruction(),
    }[phase]
    parts.append(instruction)
    return [
        {"role": "system",
         "content": phase_system(phase, tools_enabled)},
        {"role": "user",
         "content": "\n\n".join(p for p in parts if p)},
    ]
