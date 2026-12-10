"""AI相談の実行と表示データ（Issue #75 第2段）。

プロンプトの組み立て、OpenAI互換 API への実行、相談レコードの
応答変換と画面用データを置く。文脈の組み立ては
core/ai_context.py、HTTP の扱いは routes/ai_consultations.py と
routes/pages/ai_consultation.py 側にある。回答本文・文脈・
APIキーはログに出さない。
"""
import json
import logging
import time

import httpx

from app.core.ai_tools import (
    CALCULATE_TOOL_DEFINITIONS,
    TOOL_DEFINITIONS,
    execute_tool,
)
from app.core.ai_tool_call_text import parse_text_tool_calls
from app.core.ai_settings import (
    DEFAULT_TIMEOUT_SECONDS,
    parse_skill_frontmatter,
    request_template_out,
    sampling_params,
)
from app.db import db
from app.observability import emit_event
from app.text_sanitize import strip_control_chars

logger = logging.getLogger(__name__)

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

FINAL_GENERATION_TOOL_CALL_ERROR = (
    "モデルが解釈できない形式でツール呼び出しを返しました"
    "（ツール往復の上限到達後の最終生成）"
)

# 通常フェーズのツール往復上限（全ツールが使える）。
MAX_TOOL_ROUNDS = 10
# 最終フェーズ（calculate のみ）の往復上限。calculate 自体は
# ローカルで速いが、往復ごとにモデル生成の時間とコストがかかる
# ため、通常フェーズと同じ上限で無限往復を止める。依存関係の
# ある計算を順に行う用途にはこの回数で足りる想定で、上限に
# 達したらツールなしの確定生成へ移る。
MAX_FINAL_CALCULATE_ROUNDS = 10

STATUS_LABELS = {
    "running": "回答作成中",
    "succeeded": "完了",
    "failed": "失敗",
}

# ---------------------------------------------------------------- プロンプトと実行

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


def _response_error_summary(response):
    try:
        body = response.json()
    except Exception:
        return ""
    if isinstance(body, dict):
        err = body.get("error")
        if isinstance(err, dict) and err.get("message"):
            return str(err["message"])
        if isinstance(err, str):
            return err
        if body.get("message"):
            return str(body["message"])
    return ""


def _extract_answer(body):
    if isinstance(body, dict):
        choices = body.get("choices")
        if isinstance(choices, list) and choices:
            message = choices[0].get("message") or {}
            if message.get("content"):
                return str(message["content"])
            if choices[0].get("text"):
                return str(choices[0]["text"])
        for key in ("answer", "content", "text"):
            if body.get(key):
                return str(body[key])
    raise RuntimeError("APIの応答から回答本文を読み取れませんでした")


def _post_chat(connection, messages, tools=None, timeout=None):
    url = connection["endpoint"].rstrip("/") + "/chat/completions"
    headers = {}
    if connection["api_key"]:
        headers["Authorization"] = f"Bearer {connection['api_key']}"
    # connection は dict／DB行（dict_row）で、いずれも .get を持つ。
    if timeout is None:
        timeout = _connection_timeout(connection)
    payload = {"model": connection["model"], "messages": list(messages)}
    # 生成パラメータは設定した項目だけを送る（空欄は含めず、
    # サーバ既定のまま。0 も設定値として送る）。
    for name, value in sampling_params(connection).items():
        if value is not None:
            payload[name] = value
    if tools:
        payload["tools"] = tools
    try:
        with httpx.Client(timeout=float(timeout)) as client:
            response = client.post(url, json=payload, headers=headers)
    except httpx.TimeoutException:
        raise RuntimeError(
            "APIへの接続がタイムアウトしました。"
            "時間をおいて新しい相談として再実行してください")
    except httpx.HTTPError as e:
        raise RuntimeError(
            f"APIに接続できませんでした: {e.__class__.__name__}: {e}")
    if response.status_code >= 400:
        summary = _response_error_summary(response)
        detail = f"HTTP {response.status_code}"
        if summary:
            detail += f": {summary}"
        raise RuntimeError(f"APIがエラーを返しました（{detail}）")
    try:
        body = response.json()
    except Exception:
        raise RuntimeError("APIの応答が不正で回答を読み取れませんでした")
    return body


def _connection_timeout(connection):
    raw_timeout = connection.get("timeout_seconds")
    return (
        float(raw_timeout) if raw_timeout is not None
        else float(DEFAULT_TIMEOUT_SECONDS))


def _new_stats():
    return {"rounds": 0, "input_tokens": 0, "output_tokens": 0,
            "has_usage": False}


def _accumulate_usage(stats, body):
    if stats is None or not isinstance(body, dict):
        return
    usage = body.get("usage")
    if not isinstance(usage, dict):
        return
    if "prompt_tokens" not in usage and "completion_tokens" not in usage:
        return
    stats["has_usage"] = True
    for source_key, stats_key in (
            ("prompt_tokens", "input_tokens"),
            ("completion_tokens", "output_tokens")):
        try:
            stats[stats_key] += int(usage.get(source_key) or 0)
        except (TypeError, ValueError):
            pass


def _timed_post_chat(connection, messages, stats, tools=None,
                     timeout=None):
    """API呼び出しを行い (応答, 所要秒) を返し、usage を stats に足す。"""
    started = time.monotonic()
    body = _post_chat(connection, messages, tools=tools, timeout=timeout)
    elapsed = time.monotonic() - started
    _accumulate_usage(stats, body)
    return body, elapsed


def _summary_attrs(stats):
    attrs = {"rounds": stats["rounds"] if stats else 0}
    if stats and stats.get("has_usage"):
        attrs["input_tokens"] = stats["input_tokens"]
        attrs["output_tokens"] = stats["output_tokens"]
    return attrs


def _emit_round(consultation_id, round_no, source, tool_calls_count,
                content, elapsed, stats=None):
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


def _call_chat_completions(connection, messages):
    return _extract_answer(_post_chat(connection, messages))


def _message_of(body):
    if isinstance(body, dict):
        choices = body.get("choices")
        if isinstance(choices, list) and choices:
            return choices[0].get("message") or {}
    return {}


def _remaining_or_raise(deadline):
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        raise RuntimeError(
            "APIへの接続がタイムアウトしました。"
            "時間をおいて新しい相談として再実行してください")
    return remaining


def _parse_text_tool_calls_or_raise(content, consultation_id=None,
                                    round_no=None):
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
                            stats):
    """解釈不能で失敗したラウンドの記録を出す。

    API応答は得られているため「完了したラウンド」として数える。
    呼び出し元はテキスト形式の解釈経由（text_healing）までは判明して
    いるが、ツール件数は解釈できないため不明を表す -1 とする。
    """
    _emit_round(consultation_id, round_no, "text_healing", -1, content,
                elapsed, stats)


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
                        counter=None, phase=None):
    """tool_calls を実行して結果を会話へ追加し、実行数を返す。"""
    for call in tool_calls:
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


def _emit_final_retry(consultation_id, succeeded):
    """再送の実施と結果を記録する（回答本文は含めない）。"""
    emit_event(
        "ai_consultation.final_retry",
        severity="INFO" if succeeded else "WARNING",
        consultation_id=consultation_id, succeeded=succeeded,
    )


def _retry_final_generation(connection, current, consultation_id,
                            deadline, stats, count, original_error):
    """最終生成の失敗を、明示指示を末尾に足した再送1回で救済する。

    再送も全体の deadline の対象とし、残り時間がなければ再送せず
    元の失敗で確定させる。再送の応答が文章であれば回答として返し、
    ツール呼び出し等が返れば失敗で確定させる。再送はラウンドとして
    数えず、結果は ai_consultation.final_retry にのみ記録する。
    """
    try:
        remaining = _remaining_or_raise(deadline)
    except RuntimeError:
        raise original_error
    retry_messages = list(current) + [
        {"role": "user", "content": FINAL_RETRY_INSTRUCTION}]
    try:
        body, _elapsed = _timed_post_chat(
            connection, retry_messages, stats, timeout=remaining)
        message = _message_of(body)
        if message.get("tool_calls") or _parse_text_tool_calls_or_raise(
                message.get("content")) is not None:
            raise RuntimeError(FINAL_GENERATION_TOOL_CALL_ERROR)
        answer = _extract_answer(body)
    except RuntimeError:
        _emit_final_retry(consultation_id, False)
        raise
    _emit_final_retry(consultation_id, True)
    return answer, count


class _FinalRetryNeeded(Exception):
    """最終フェーズの応答を再送で救済すべきことを表す内部例外。

    許可されていないツール呼び出し（calculate との同時返却を
    含む）や解釈不能な応答では、どれも実行せずに再送へ進む。
    その時点までのツール実行回数を保持し、再送成功時の
    tool_calls_count に最終フェーズの実行分も数えられるように
    する。
    """

    def __init__(self, original_error, count):
        super().__init__(str(original_error))
        self.original_error = original_error
        self.count = count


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
                          max_rounds, first_round_no, phase):
    """許可ツール集合と往復上限で定義される1フェーズを実行する。

    文章回答が返れば (回答, 実行回数, 次のラウンド番号) を返し、
    上限までツール往復が続けば回答を None として返す。
    allowed_names が None の通常フェーズは制限なしで、不明な
    ツールも従来どおりエラー文字列としてモデルへ返す。制限の
    ある最終・確定フェーズで許可外のツール呼び出し（許可された
    ものとの同時返却を含む）や解釈不能な応答が返れば、どれも
    実行せず _FinalRetryNeeded を送出して再送へ進む。
    """
    for round_no in range(first_round_no, first_round_no + max_rounds):
        remaining = _remaining_or_raise(deadline)
        body, round_elapsed = _timed_post_chat(
            connection, current, stats, tools=tools, timeout=remaining)
        message = _message_of(body)
        content = message.get("content")
        tool_calls = message.get("tool_calls")
        source = "structured"
        if not tool_calls:
            try:
                parsed = _parse_text_tool_calls_or_raise(
                    content, consultation_id, round_no)
            except RuntimeError as e:
                _emit_unparseable_round(
                    consultation_id, round_no, content, round_elapsed,
                    stats)
                if allowed_names is not None:
                    raise _FinalRetryNeeded(e, count) from e
                raise
            if parsed is None:
                _emit_round(consultation_id, round_no, "structured", 0,
                            content, round_elapsed, stats)
                return _extract_answer(body), count, round_no + 1
            source = "text_healing"
            message = _healed_assistant_message(content, parsed, count)
            tool_calls = message["tool_calls"]
        _emit_round(consultation_id, round_no, source, len(tool_calls),
                    content, round_elapsed, stats)
        _raise_if_disallowed_tool_calls(tool_calls, allowed_names, count)
        current.append(message)
        count = _execute_tool_calls(
            current, tool_calls, consultation_id, count, counter,
            phase=phase)
    return None, count, first_round_no + max_rounds


def _run_with_tools(connection, messages, consultation_id, started,
                    counter=None, stats=None):
    """ツール往復付きで実行し (回答, ツール実行回数) を返す。

    フェーズは許可ツール集合と往復上限で切り替わる。通常
    フェーズ（全ツール、上限10回）の後は最終フェーズ
    （calculate のみ、上限10回）へ移り、その上限にも達したら
    ツールなしの確定生成を1回行う。最終・確定フェーズで
    許可外のツール呼び出し等が返れば、実行せずツールなし・
    明示指示付きの再送1回で救済する。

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
            max_rounds=max_rounds, first_round_no=round_no, phase=phase)

    answer, count, round_no = run_phase(
        count, 1, tools=TOOL_DEFINITIONS, allowed_names=None,
        max_rounds=MAX_TOOL_ROUNDS, phase="normal")
    if answer is not None:
        return answer, count
    try:
        answer, count, round_no = run_phase(
            count, round_no, tools=CALCULATE_TOOL_DEFINITIONS,
            allowed_names={"calculate"},
            max_rounds=MAX_FINAL_CALCULATE_ROUNDS, phase="final")
        if answer is not None:
            return answer, count
        answer, count, _round_no = run_phase(
            count, round_no, tools=None, allowed_names=set(),
            max_rounds=1, phase="final")
        return answer, count
    except _FinalRetryNeeded as e:
        return _retry_final_generation(
            connection, current, consultation_id, deadline, stats,
            e.count, e.original_error)


def _finish(conn, consultation_id, status, answer, error, elapsed,
            tool_calls_count=0):
    # 回答本文・失敗理由は外部由来のため、保存前に制御文字を
    # 除去する（ツールON/OFFどちらの経路もここを通る。#415）。
    conn.execute(
        "UPDATE ai_consultations SET status=%s, answer=%s, error=%s,"
        " elapsed_seconds=%s, tool_calls_count=%s WHERE id=%s",
        (status, strip_control_chars(answer),
         strip_control_chars(error), elapsed, tool_calls_count,
         consultation_id),
    )
    conn.commit()


def _finish_failed(consultation_id, reason, elapsed, tool_calls_count=0):
    """失敗の確定を試みる。確定自体の失敗で実行を止めないが、
    確定できなかった事実は ERROR ログに残す（痕跡なく running の
    まま残ることを防ぐ）。"""
    try:
        with db() as conn:
            _finish(conn, consultation_id, "failed", None, reason, elapsed,
                    tool_calls_count)
    except Exception as e:
        try:
            emit_event(
                "ai_consultation.finish_failed", severity="ERROR",
                consultation_id=consultation_id, reason=reason,
                error=f"{e.__class__.__name__}: {e}",
            )
        except Exception:
            logger.exception(
                "AI相談の失敗確定に失敗し、ログ記録もできませんでした"
                " consultation_id=%s", consultation_id)


def _snapshot_sampling_params(conn, consultation_id, connection):
    """実際に使う生成パラメータの控えを相談レコードへ確定させる。

    送信前に書くので、接続を後から変えても書き換わらず、
    APIが失敗した相談にも残る。
    """
    params = sampling_params(connection)
    conn.execute(
        "UPDATE ai_consultations SET temperature=%s,"
        " top_p=%s, top_k=%s, repeat_penalty=%s"
        " WHERE id=%s",
        (params["temperature"], params["top_p"],
         params["top_k"], params["repeat_penalty"],
         consultation_id),
    )
    conn.commit()


def run_consultation(consultation_id):
    """相談を非同期に実行し、成功・失敗いずれかに必ず確定させる。"""
    started = time.monotonic()
    tool_calls_count = 0
    stats = _new_stats()
    try:
        with db() as conn:
            row = conn.execute(
                "SELECT * FROM ai_consultations WHERE id = %s",
                (consultation_id,),
            ).fetchone()
            if row is None:
                return
            connection = conn.execute(
                "SELECT * FROM ai_connections WHERE id = %s",
                (row["connection_id"],),
            ).fetchone()
            if connection is not None:
                _snapshot_sampling_params(conn, consultation_id, connection)
        if connection is None:
            raise RuntimeError("モデル接続が削除されています")
        messages = build_messages(
            row["skill_markdown"], row["context"], row["request"])
        tools_enabled = False
        try:
            tools_enabled = bool(connection.get("tools_enabled"))
        except Exception:
            tools_enabled = False
        if tools_enabled:
            messages[0]["content"] = BASE_INSTRUCTION + TOOL_CARD_GUIDANCE
            counter = [0]
            try:
                answer, tool_calls_count = _run_with_tools(
                    connection, messages, consultation_id, started,
                    counter, stats)
            except Exception:
                tool_calls_count = counter[0]
                raise
        else:
            body, round_elapsed = _timed_post_chat(
                connection, messages, stats)
            answer = _extract_answer(body)
            content = _message_of(body).get("content")
            _emit_round(consultation_id, 1, "structured", 0,
                        content if isinstance(content, str) else answer,
                        round_elapsed, stats)
        elapsed = time.monotonic() - started
        with db() as conn:
            _finish(conn, consultation_id, "succeeded", answer, None,
                    elapsed, tool_calls_count)
        emit_event(
            "ai_consultation.completed",
            consultation_id=consultation_id, code=row["code"],
            elapsed_seconds=round(elapsed, 3),
            **_summary_attrs(stats),
        )
    except Exception as e:
        elapsed = time.monotonic() - started
        # 失敗理由は保存とログ（app_logs）の両方へ行くため、
        # 生成時点で制御文字を除去する（#415）。
        reason = strip_control_chars(str(e)) or e.__class__.__name__
        _finish_failed(consultation_id, reason, elapsed, tool_calls_count)
        emit_event(
            "ai_consultation.failed", severity="ERROR",
            consultation_id=consultation_id, reason=reason,
            **_summary_attrs(stats),
        )


# ---------------------------------------------------------------- 応答変換と画面用データ

def consultation_out(row):
    created = row["created_at"]
    return {
        "id": row["id"],
        "created_at": created.isoformat() if created else None,
        "code": row["code"],
        "skill_id": row["skill_id"],
        "skill_name": row["skill_name"],
        "skill_markdown": row["skill_markdown"],
        "connection_id": row["connection_id"],
        "connection_name": row["connection_name"],
        "model": row["model"],
        "context": row["context"],
        "request": row["request"],
        "answer": row["answer"],
        "elapsed_seconds": row["elapsed_seconds"],
        "status": row["status"],
        "tool_calls_count": row.get("tool_calls_count") or 0,
        **sampling_params(row),
        "error": row["error"],
        "failure_reason": row["error"],
    }


def _display_row(row):
    d = dict(row)
    created = row["created_at"]
    d["created_at_text"] = (
        created.strftime("%Y-%m-%d %H:%M") if created else "―")
    d["status_label"] = STATUS_LABELS.get(row["status"], row["status"])
    elapsed = row["elapsed_seconds"]
    d["elapsed_text"] = f"{elapsed:.1f}秒" if elapsed is not None else "―"
    try:
        d["tool_calls_count"] = row["tool_calls_count"] or 0
    except Exception:
        d["tool_calls_count"] = 0
    return d


def load_ai_section(conn, code):
    """銘柄詳細画面のAI相談の節に渡すデータ。"""
    connections = [
        dict(r) for r in conn.execute(
            "SELECT id, name, model FROM ai_connections ORDER BY id"
        ).fetchall()
    ]
    skills = []
    for r in conn.execute(
            "SELECT * FROM ai_skills ORDER BY id").fetchall():
        name, description = parse_skill_frontmatter(r["markdown"])
        skills.append(
            {"id": r["id"], "name": name, "description": description})
    request_templates = [
        request_template_out(r) for r in conn.execute(
            "SELECT * FROM ai_request_templates ORDER BY id"
        ).fetchall()
    ]
    consultations = [
        _display_row(r) for r in conn.execute(
            "SELECT * FROM ai_consultations WHERE code = %s"
            " ORDER BY id DESC", (code,),
        ).fetchall()
    ]
    return dict(
        ai_connections=connections, ai_skills=skills,
        ai_request_templates=request_templates,
        ai_consultations=consultations,
        ai_has_running=any(
            c["status"] == "running" for c in consultations),
    )


def load_consultation_display(conn, consultation_id):
    row = conn.execute(
        "SELECT * FROM ai_consultations WHERE id = %s",
        (consultation_id,),
    ).fetchone()
    if row is None:
        return None
    stock = conn.execute(
        "SELECT name FROM stocks WHERE code = %s", (row["code"],),
    ).fetchone()
    d = _display_row(row)
    d["stock_name"] = stock["name"] if stock else row["code"]
    return d
