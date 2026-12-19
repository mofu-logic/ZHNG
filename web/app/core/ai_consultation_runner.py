"""AI相談のツール往復の実行ループとフェーズ制御。

Issue #420 で ai_consultation から分割。通常／最終／確定フェーズの
切り替え、テキスト形式ツールコールのヒーリング、最終生成の再送救済、
ラウンド記録を置く。API呼び出し・ツール実行・イベント記録・単調時計と、往復上限・
ツール定義は呼び出し側から受け取る（差し替え境界は ai_consultation
側に残し、ファサード経由の定数差し替えを静かに無効にしないため）。
回答本文はログに出さない。

最終再送は最終フェーズと同じ形（calculate のみ・同じ往復上限・
上限到達後はツールなしの確定生成）にそろえる（Issue #546）。
ただし再送は明示指示を末尾に足して1回だけ発動し、ラウンドとして
数えず、再送内の失敗（calculate 以外のツール・空の応答・前置き
だけの応答・解釈不能）ではさらなる再送をせず失敗確定する点が
最終フェーズと異なるため、実行ループは分けて判定を共有する。
"""
import json
import re

from app.core.ai_chat_client import (
    ConsultationCancelled as ConsultationCancelled,
    _connection_timeout,
    _extract_answer,
    _message_of,
)
from app.core.ai_prompt import (
    FINAL_RETRY_CONTINUATION_INSTRUCTION,
    FINAL_RETRY_INSTRUCTION,
)
from app.core.ai_settings import DEFAULT_MAX_TOOL_ROUNDS
from app.core.ai_tool_call_text import parse_text_tool_calls
# 一時デバッグ（Issue #472）。外し方は ai_trace_debug 参照。
from app.core.ai_trace_debug import call_with_trace_label


FINAL_GENERATION_TOOL_CALL_ERROR = (
    "モデルが解釈できない形式でツール呼び出しを返しました"
    "（ツール往復の上限到達後の最終生成）"
)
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
_PRELUDE_JUDGMENT_MARKERS = (
    "と判断します", "判断不能", "結論は", "結論です")

# 通常フェーズのツール往復上限（全ツールが使える）の既定値。
# 接続ごとに設定でき（Issue #424）、未設定の接続ではこの値を使う。
# 既定値の正は ai_settings.DEFAULT_MAX_TOOL_ROUNDS。
MAX_TOOL_ROUNDS = DEFAULT_MAX_TOOL_ROUNDS
# 最終フェーズ（calculate のみ）の往復上限。calculate 自体は
# ローカルで速いが、往復ごとにモデル生成の時間とコストがかかる
# ため、通常フェーズと同じ上限で無限往復を止める。依存関係の
# ある計算を順に行う用途にはこの回数で足りる想定で、上限に
# 達したらツールなしの確定生成へ移る。
MAX_FINAL_CALCULATE_ROUNDS = 10


def _raise_if_cancelled(is_cancelled):
    """取消されていれば ConsultationCancelled を送出する。"""
    if is_cancelled is not None and is_cancelled():
        raise ConsultationCancelled("相談が取り消されました")


def _emit_round(consultation_id, round_no, source, tool_calls_count,
                content, elapsed, stats=None, *, emit_event):
    if stats is not None:
        stats["rounds"] = round_no
    emit_event(
        "ai_consultation.round",
        consultation_id=consultation_id, round=round_no, source=source,
        tool_calls_count=tool_calls_count,
        response_chars=len(content) if isinstance(content, str) else 0,
        elapsed_seconds=round(elapsed, 3),
    )


def _format_kind(content):
    if not isinstance(content, str):
        return "other"
    text = content.strip()
    if text.startswith("<"):
        return "xml"
    if text.startswith("{") or text.startswith("["):
        return "json"
    return "other"


def _remaining_or_raise(deadline, monotonic):
    remaining = deadline - monotonic()
    if remaining <= 0:
        raise RuntimeError(
            "APIへの接続がタイムアウトしました。"
            "時間をおいて新しい相談として再実行してください")
    return remaining


def _parse_text_tool_calls_or_raise(content, consultation_id=None,
                                    round_no=None, *, emit_event):
    """テキスト形式を解釈し、解釈不能なら失敗用の RuntimeError にする。"""
    try:
        return parse_text_tool_calls(content)
    except ValueError as e:
        if consultation_id is not None:
            emit_event(
                "ai_consultation.unparseable", severity="WARNING",
                consultation_id=consultation_id, round=round_no,
                response_chars=(
                    len(content) if isinstance(content, str) else 0),
                format_kind=_format_kind(content),
            )
        raise RuntimeError(
            "モデルが解釈できない形式でツール呼び出しを返しました"
            f": {e}") from e


def _emit_unparseable_round(consultation_id, round_no, content, elapsed,
                            stats, *, emit_event):
    """解釈不能で失敗したラウンドの記録を出す。

    API応答は得られているため「完了したラウンド」として数える。
    呼び出し元はテキスト形式の解釈経由（text_healing）までは判明して
    いるが、ツール件数は解釈できないため不明を表す -1 とする。
    """
    _emit_round(consultation_id, round_no, "text_healing", -1, content,
                elapsed, stats, emit_event=emit_event)


def _healed_assistant_message(content, parsed, base):
    """解釈した呼び出しを構造化 tool_calls を含む assistant 応答にする。"""
    calls = []
    for i, item in enumerate(parsed):
        calls.append({
            "id": f"call_text_{base + i + 1}",
            "type": "function",
            "function": {
                "name": item["name"],
                "arguments": json.dumps(
                    item["arguments"], ensure_ascii=False),
            },
        })
    return {"role": "assistant", "content": content,
            "tool_calls": calls}


def _execute_tool_calls(current, tool_calls, consultation_id, count,
                        counter=None, phase=None, *, execute_tool,
                        is_cancelled=None):
    """tool_calls を実行して結果を会話へ追加し、実行数を返す。"""
    for call in tool_calls:
        _raise_if_cancelled(is_cancelled)
        func = (call or {}).get("function") or {}
        try:
            arguments = json.loads(func.get("arguments") or "{}")
        except Exception:
            arguments = {}
        content = execute_tool(
            func.get("name"), arguments,
            consultation_id=consultation_id, phase=phase)
        count += 1
        if counter is not None:
            counter[0] = count
        current.append({
            "role": "tool",
            "tool_call_id": (call or {}).get("id"),
            "content": content,
        })
    return count


def _emit_final_retry(consultation_id, succeeded, *, emit_event):
    """再送の実施と結果を記録する（回答本文は含めない）。"""
    emit_event(
        "ai_consultation.final_retry",
        severity="INFO" if succeeded else "WARNING",
        consultation_id=consultation_id, succeeded=succeeded,
    )


def _answer_or_none(body):
    """応答から回答本文を取り出し、読み取れなければ None を返す。"""
    try:
        return _extract_answer(body)
    except RuntimeError:
        return None


def _is_declaration_sentence(sentence):
    """文が「これから分析・確認・まとめ等を行う」宣言だけか。"""
    text = re.sub(r"^[#>\-*・\s]+", "", sentence.strip())
    text = text.rstrip("！!？?")
    if text in _PRELUDE_ACKNOWLEDGEMENTS:
        return True
    if any(marker in text for marker in _PRELUDE_JUDGMENT_MARKERS):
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


def _run_final_retry_rounds(connection, retry_messages, consultation_id,
                            deadline, stats, count, counter, *,
                            timed_post_chat, execute_tool, emit_event,
                            monotonic, calculate_tool_definitions,
                            max_calculate_rounds, is_cancelled=None):
    """再送内の生成を回し (回答, ツール実行回数) を返す。

    最終フェーズと同じ形で、calculate のみの往復を上限まで許し、
    上限到達後はツールなしの確定生成を1回行う。calculate 以外の
    ツール呼び出し（構造化／テキスト形式、上限後の確定生成での
    calculate を含む）は実行せず失敗確定し、空・前置きだけの
    応答も回答として受け取らず失敗確定する（さらなる再送は
    しない）。
    """
    retry_round = 0
    while True:
        _raise_if_cancelled(is_cancelled)
        remaining = _remaining_or_raise(deadline, monotonic)
        tools = (
            calculate_tool_definitions
            if retry_round < max_calculate_rounds else None)
        # 一時デバッグ（Issue #472）: 再送の生成もトレースする。
        body, _elapsed = call_with_trace_label(
            timed_post_chat, connection, retry_messages, stats,
            tools=tools, timeout=remaining, is_cancelled=is_cancelled,
            trace_label=f"consultation-{consultation_id}-retry")
        message = _message_of(body)
        content = message.get("content")
        tool_calls = message.get("tool_calls")
        if not tool_calls:
            parsed = _parse_text_tool_calls_or_raise(
                content, emit_event=emit_event)
            if parsed is None:
                answer = _answer_or_none(body)
                kind = _incomplete_kind(answer)
                if kind is not None:
                    raise RuntimeError(
                        _incomplete_error(kind, in_retry=True))
                return answer, count
            message = _healed_assistant_message(content, parsed, count)
            tool_calls = message["tool_calls"]
        names = [((call or {}).get("function") or {}).get("name")
                 for call in tool_calls]
        if not tools or any(name != "calculate" for name in names):
            raise RuntimeError(FINAL_GENERATION_TOOL_CALL_ERROR)
        _raise_if_cancelled(is_cancelled)
        retry_messages.append(message)
        count = _execute_tool_calls(
            retry_messages, tool_calls, consultation_id, count, counter,
            phase="final", execute_tool=execute_tool,
            is_cancelled=is_cancelled)
        retry_round += 1


def _retry_final_generation(connection, current, consultation_id,
                            deadline, stats, count, original_error, *,
                            timed_post_chat, execute_tool, emit_event,
                            monotonic, calculate_tool_definitions,
                            max_calculate_rounds=MAX_FINAL_CALCULATE_ROUNDS,
                            counter=None, prelude=None,
                            is_cancelled=None):
    """失敗した生成を、明示指示を末尾に足した再送で救済する。

    再送の発動は1回だけとし、再送内では最終フェーズと同じ形で
    calculate のみを上限（最終フェーズの往復上限を共有）まで
    使える。調査系ツールは止めたままで、上限到達後はツールなし
    の確定生成へ移る。再送も全体の deadline の対象とし、残り
    時間がなければ再送せず元の失敗で確定させる。再送はラウンド
    として数えず、結果は ai_consultation.final_retry に1件だけ
    記録する。前置きだけの応答を契機とする場合は、文脈に含めた
    前置きの続きを書かせ、最終回答は前置きと続きを合わせる。
    """
    _raise_if_cancelled(is_cancelled)
    try:
        _remaining_or_raise(deadline, monotonic)
    except RuntimeError:
        raise original_error
    instruction = FINAL_RETRY_INSTRUCTION + (
        FINAL_RETRY_CONTINUATION_INSTRUCTION if prelude else "")
    retry_messages = list(current) + [
        {"role": "user", "content": instruction}]
    try:
        answer, count = _run_final_retry_rounds(
            connection, retry_messages, consultation_id, deadline,
            stats, count, counter, timed_post_chat=timed_post_chat,
            execute_tool=execute_tool, emit_event=emit_event,
            monotonic=monotonic,
            calculate_tool_definitions=calculate_tool_definitions,
            max_calculate_rounds=max_calculate_rounds,
            is_cancelled=is_cancelled)
    except RuntimeError:
        _emit_final_retry(consultation_id, False, emit_event=emit_event)
        raise
    _emit_final_retry(consultation_id, True, emit_event=emit_event)
    if prelude and not answer.lstrip().startswith(prelude.strip()):
        answer = f"{prelude}\n\n{answer}"
    return answer, count


class _FinalRetryNeeded(Exception):
    """応答を最終再送で救済すべきことを表す内部例外。

    制限のあるフェーズで許可されていないツール呼び出し
    （calculate との同時返却を含む）や解釈不能な応答では、どれも
    実行せずに再送へ進む。空の応答と前置きだけの応答も、通常
    フェーズを含め即失敗・回答確定にせず再送へ進む（Issue #546）。
    その時点までのツール実行回数を保持し、再送成功時の
    tool_calls_count にそれまでの実行分も数えられるようにする。
    前置きだけの応答では前置き本文も保持し、再送で続きを書かせて
    最終回答に合わせる。
    """

    def __init__(self, original_error, count, prelude=None):
        super().__init__(str(original_error))
        self.original_error = original_error
        self.count = count
        self.prelude = prelude


def _raise_if_disallowed_tool_calls(tool_calls, allowed_names, count):
    """制限のあるフェーズで許可外のツール呼び出しがあれば再送へ進む。

    許可されたものとの同時返却でも、どれも実行せずに
    _FinalRetryNeeded を送出する。allowed_names が None の
    通常フェーズは制限なしで何もしない。
    """
    if allowed_names is None:
        return
    names = [((call or {}).get("function") or {}).get("name")
             for call in tool_calls]
    if any(name not in allowed_names for name in names):
        raise _FinalRetryNeeded(
            RuntimeError(FINAL_GENERATION_TOOL_CALL_ERROR), count)


def _run_generation_phase(connection, current, consultation_id, deadline,
                          stats, count, counter, *, tools, allowed_names,
                          max_rounds, first_round_no, phase,
                          timed_post_chat, execute_tool, emit_event,
                          monotonic, is_cancelled=None):
    """許可ツール集合と往復上限で定義される1フェーズを実行する。

    文章回答が返れば (回答, 実行回数, 次のラウンド番号) を返し、
    上限までツール往復が続けば回答を None として返す。
    allowed_names が None の通常フェーズは制限なしで、不明な
    ツールも従来どおりエラー文字列としてモデルへ返す。制限の
    ある最終・確定フェーズで許可外のツール呼び出し（許可された
    ものとの同時返却を含む）や解釈不能な応答が返れば、どれも
    実行せず _FinalRetryNeeded を送出して再送へ進む。空の応答と
    前置きだけの応答は、通常フェーズを含め全フェーズで回答として
    受け取らず再送へ進む（Issue #546）。前置きは文脈へ残し、
    再送で続きを書かせる。
    """
    for round_no in range(first_round_no, first_round_no + max_rounds):
        _raise_if_cancelled(is_cancelled)
        remaining = _remaining_or_raise(deadline, monotonic)
        # 一時デバッグ（Issue #472）: フェーズ・ラウンドごとに
        # トレースファイルを分ける。
        body, round_elapsed = call_with_trace_label(
            timed_post_chat, connection, current, stats, tools=tools,
            timeout=remaining, is_cancelled=is_cancelled,
            trace_label=(
                f"consultation-{consultation_id}-{phase}"
                f"-round-{round_no}"))
        message = _message_of(body)
        content = message.get("content")
        tool_calls = message.get("tool_calls")
        source = "structured"
        if not tool_calls:
            try:
                parsed = _parse_text_tool_calls_or_raise(
                    content, consultation_id, round_no,
                    emit_event=emit_event)
            except RuntimeError as e:
                _emit_unparseable_round(
                    consultation_id, round_no, content, round_elapsed,
                    stats, emit_event=emit_event)
                if allowed_names is not None:
                    raise _FinalRetryNeeded(e, count) from e
                raise
            if parsed is None:
                _emit_round(consultation_id, round_no, "structured", 0,
                            content, round_elapsed, stats,
                            emit_event=emit_event)
                _raise_if_cancelled(is_cancelled)
                answer = _answer_or_none(body)
                kind = _incomplete_kind(answer)
                if kind is None:
                    return answer, count, round_no + 1
                if kind == "prelude":
                    current.append(
                        {"role": "assistant", "content": answer})
                raise _FinalRetryNeeded(
                    RuntimeError(_incomplete_error(kind)), count,
                    prelude=answer if kind == "prelude" else None)
            source = "text_healing"
            message = _healed_assistant_message(content, parsed, count)
            tool_calls = message["tool_calls"]
        _emit_round(consultation_id, round_no, source, len(tool_calls),
                    content, round_elapsed, stats, emit_event=emit_event)
        _raise_if_cancelled(is_cancelled)
        _raise_if_disallowed_tool_calls(tool_calls, allowed_names, count)
        current.append(message)
        count = _execute_tool_calls(
            current, tool_calls, consultation_id, count, counter,
            phase=phase, execute_tool=execute_tool,
            is_cancelled=is_cancelled)
    return None, count, first_round_no + max_rounds


def run_with_tools(connection, messages, consultation_id, started,
                   counter=None, stats=None, *, timed_post_chat,
                   execute_tool, emit_event, monotonic, max_tool_rounds,
                   max_final_calculate_rounds, tool_definitions,
                   calculate_tool_definitions, is_cancelled=None):
    """ツール往復付きで実行し (回答, ツール実行回数) を返す。

    フェーズは許可ツール集合と往復上限で切り替わる。通常
    フェーズ（全ツール、上限10回）の後は最終フェーズ
    （calculate のみ、上限10回）へ移り、その上限にも達したら
    ツールなしの確定生成を1回行う。最終・確定フェーズで許可外の
    ツール呼び出し等が返った場合と、通常フェーズを含め空の応答・
    前置きだけの応答が返った場合は、明示指示付きの最終再送で
    救済する。再送内でも calculate のみを最終フェーズと同じ
    上限まで使え、上限到達後はツールなしの確定生成へ移る
    （Issue #546）。

    全体の制限は接続タイムアウトに従い、開始からの deadline を
    各API呼び出しの残り時間として適用する。
    """
    deadline = started + _connection_timeout(connection)
    count = 0
    current = list(messages)

    def run_phase(count, round_no, *, tools, allowed_names, max_rounds,
                  phase):
        return _run_generation_phase(
            connection, current, consultation_id, deadline, stats, count,
            counter, tools=tools, allowed_names=allowed_names,
            max_rounds=max_rounds, first_round_no=round_no, phase=phase,
            timed_post_chat=timed_post_chat, execute_tool=execute_tool,
            emit_event=emit_event, monotonic=monotonic,
            is_cancelled=is_cancelled)

    try:
        answer, count, round_no = run_phase(
            count, 1, tools=tool_definitions, allowed_names=None,
            max_rounds=max_tool_rounds, phase="normal")
        if answer is not None:
            return answer, count
        answer, count, round_no = run_phase(
            count, round_no, tools=calculate_tool_definitions,
            allowed_names={"calculate"},
            max_rounds=max_final_calculate_rounds, phase="final")
        if answer is not None:
            return answer, count
        answer, count, _round_no = run_phase(
            count, round_no, tools=None, allowed_names=set(),
            max_rounds=1, phase="final")
        return answer, count
    except _FinalRetryNeeded as e:
        return _retry_final_generation(
            connection, current, consultation_id, deadline, stats,
            e.count, e.original_error, timed_post_chat=timed_post_chat,
            execute_tool=execute_tool, emit_event=emit_event,
            monotonic=monotonic,
            calculate_tool_definitions=calculate_tool_definitions,
            max_calculate_rounds=max_final_calculate_rounds,
            counter=counter, prelude=e.prelude,
            is_cancelled=is_cancelled)
