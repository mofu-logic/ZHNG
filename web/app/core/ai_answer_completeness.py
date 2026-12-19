"""AI相談の回答が空・前置きだけかどうかを判定する（Issue #546）。

実行ループ（ai_consultation_runner）から切り出した判定専用の
モジュール。回答として受け取れない応答の種類（空／前置きだけ）と
失敗確定時の理由文を置く。再送するかどうか等の制御は実行ループ側
が決める。回答本文はログに出さない。
"""
import re


EMPTY_RESPONSE_ERROR = "APIの応答から回答本文を読み取れませんでした"
PRELUDE_ONLY_ERROR = (
    "モデルが前置きだけを返し、回答本文を書きませんでした")

# 前置きだけの応答と判定する文字数の上限（Issue #546）。短い正常
# 回答を誤って弾かないよう、文字数だけでは判定せず、下記の
# 「全ての文が宣言文であること」と合わせて使う。
PRELUDE_MAX_CHARS = 100

# 宣言文の文末（これから分析・確認・まとめ等を行う旨）。結論・
# 判断の断定（「監視と判断します」「結論は〜です」等）は含めない。
_PRELUDE_PROCESS = (
    r"(?:分析|確認|検討|検証|調査|整理|精査|考察|見直し|算出|計算)")
_PRELUDE_DECLARATION_END = re.compile(
    rf"(?:{_PRELUDE_PROCESS}(?:を|して|し|に)?"
    r"(?:開始します|始めます|進めます|行います|入ります"
    r"|いきます|まいります|ます|ましょう)"
    rf"|{_PRELUDE_PROCESS}(?:する|していく)?(?:予定です|つもりです)"
    r"|まとめます|まとめていきます|まとめてまいります|述べます"
    r"|見ていきます|見てまいります|進めていきます|進めてまいります"
    r"|行っていきます|行ってまいります|着手します|開始します|始めます)"
    r"(?:ね|よ)?$")
# 「これから〜ます」「まず〜ます」等で始まる宣言文。判断の断定を
# 含む文は下記の除外で宣言文としない。
_PRELUDE_DECLARATION_START = re.compile(
    r"^(?:これから|まず|以下|順に|順番に|次に|最後に|はじめに|最初に)"
    r".*(?:ます|いきます|まいります|ましょう)(?:ね|よ)?$")
_PRELUDE_ACKNOWLEDGEMENTS = {
    "承知しました", "承知いたしました", "かしこまりました",
    "了解しました", "了解です", "ありがとうございます",
}
# 結論・判断の断定を含む文は、宣言文の形でも前置きとしない。
# 文末が「見ていきます／述べます／まとめます」等でも、その前に
# 判断・行動の断定（見送り・継続・妥当・望ましい等）や、内容を
# 引用する形（「〜だとまとめます」「〜であることを述べます」
# 「〜と述べます」）があれば回答本文として扱う。逆に「結論を
# 述べます」「投資判断をまとめていきます」のように、述べる・
# まとめる対象がこれからの作業そのものなら宣言文のままにする。
# 「妥当性／妥当か」のように検証の対象を指す形は断定ではない
# ため除外する。
_PRELUDE_JUDGMENT = re.compile(
    r"と判断|判断します|判断です|判断不能"
    r"|結論は|結論です|結論として"
    r"|妥当(?!性|か)|望ましい|べき(?:です|だと|と)"
    r"|方がよい|ほうがよい|推奨"
    r"|見送り|見合わせ|現状維持"
    r"|(?:購入|買い増し|売却|売買)(?:を控え|を避け|は避け|せず)"
    r"|保有を続け|(?:保有|監視)を継続(?:し|する)"
    r"|保有継続(?:です|と判断)|監視(?:です|と判断|を継続)"
    r"|(?:売却|購入|買い増し)(?:し|する)"
    r"|(?:であること|あること|ないこと|できること|である旨)"
    r"を(?:述べます|まとめます)"
    r"|(?:だと|と)(?:述べます|まとめます|まとめていきます)")


def _is_declaration_sentence(sentence):
    """文が「これから分析・確認・まとめ等を行う」宣言だけか。"""
    text = re.sub(r"^[#>\-*・\s]+", "", sentence.strip())
    text = text.rstrip("！!？?")
    if text in _PRELUDE_ACKNOWLEDGEMENTS:
        return True
    if _PRELUDE_JUDGMENT.search(text):
        return False
    return bool(
        _PRELUDE_DECLARATION_END.search(text)
        or _PRELUDE_DECLARATION_START.match(text))


def _is_prelude_only(answer):
    """回答が前置きだけ（宣言文のみ）かどうかを判定する。

    物差し（Issue #546）: 前後の空白を除いた本文が PRELUDE_MAX_CHARS
    （100字）以下で、全ての文が宣言文（承知等の応答を含む）で
    ある場合だけ前置きとする。結論・判断・理由・見出し等を含む
    短い正常回答は、宣言文でない文を含むため前置きにならない。
    文字数だけでは弾かない。
    """
    text = answer.strip()
    if len(text) > PRELUDE_MAX_CHARS:
        return False
    sentences = [s for s in re.split(r"[。\n]+", text) if s.strip()]
    return bool(sentences) and all(
        _is_declaration_sentence(s) for s in sentences)


def _incomplete_kind(answer):
    """回答として受け取れない応答の種類を返す（空／前置きだけ）。

    空は本文が無い場合（content が None／空文字／空白のみ、
    思考だけの場合を含む）。受け取れる回答では None を返す。
    """
    if answer is None or not answer.strip():
        return "empty"
    if _is_prelude_only(answer):
        return "prelude"
    return None


def _incomplete_error(kind, *, in_retry=False):
    """空／前置きだけの応答で失敗確定させる理由文を返す。"""
    base = EMPTY_RESPONSE_ERROR if kind == "empty" else PRELUDE_ONLY_ERROR
    if in_retry:
        return f"{base}（最終再送でも回答本文が得られませんでした）"
    return base
