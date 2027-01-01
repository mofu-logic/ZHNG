"""AIでの優待情報取得（Issue #995）。

データ更新画面から手動実行する定型機能。優待情報に空欄がある銘柄
（優待内容・権利確定月・公式優待ページURLのいずれかが空欄で、
優待種別が「なし」ではない銘柄。「廃止」は対象外）について、
モデルが公式ページ（会社のIR・株主優待ページ）だけを確認し、
空欄だけを埋める。入力済みは上書きせず、公式ページの内容と
食い違う場合は「要確認」として結果表に出す。優待体感額は
手入力が正のためAIでは埋めない。

設計判断（保有株のニュース Issue #359 と同じ形）:
- reasoning_effort は medium 固定。指示文はアプリ内蔵とし、
  出力形式の機械判定と対にする。
- 結果は ai_benefit_fetch_runs / ai_benefit_fetch_items に保存し、
  再読み込み・別タブでも実行中表示と前回結果が見える。
- 情報源は公式ページだけとし、集約サイトは使わない。検索・取得は
  AI相談と同じ Web検索／Web取得の仕組みを使い、規約で自動取得が
  禁止されているドメインは既存の拒否リストで機械的に止める。
  回答に書かれたURLも同じ拒否リストで検証してから保存する。
- 確認できなかった銘柄は未設定のまま残し、次回実行で再び対象に
  なる。公式ページで優待なしと確認できた場合だけ「なし」にし、
  見つからなかっただけでは「なし」にしない。
- 反映は共通サービス層（core.benefits.update_benefit）を通し、
  反映直前に現在の値を読み直して空欄だけを埋める（実行中に
  手で編集された値を上書きしないため）。

回答本文・APIキーはログに出さない。
"""
import logging
import re
import time
from datetime import datetime, timezone
from urllib.parse import urlparse

from app.config import JST
from app.core.ai_chat_client import post_chat as _post_chat
from app.core.ai_consultation_display import format_elapsed_clock
from app.core.ai_consultation_runner import run_with_tools
from app.core.ai_settings import effective_max_tool_rounds
from app.core.ai_tool_definitions import (
    CALCULATE_TOOL_DEFINITIONS,
    TOOL_DEFINITIONS,
)
from app.core.ai_tools import execute_tool
from app.core.ai_web_fetch_blocklist import validate_fetch_not_blocked
from app.core.benefits import update_benefit
from app.db import db
from app.observability import emit_event
from app.text_sanitize import strip_control_chars

logger = logging.getLogger(__name__)

REASONING_EFFORT = "medium"
_EXTRA_PARAMS = {"reasoning_effort": REASONING_EFFORT}

# 使えるツールは Web 検索とページ取得だけに絞る（保有株のニュース
# 1段目と同じ。EDINET・国債・calculate は優待確認には要らない）。
_TOOL_DEFINITIONS = [
    definition for definition in TOOL_DEFINITIONS
    if definition["function"]["name"] in ("web_search", "web_fetch")
]

RESULT_UPDATED = "更新成功"
RESULT_NONE = "なしと判定"
RESULT_UNKNOWN = "確認できず"
RESULT_NEEDS_CHECK = "要確認"
RESULT_FAILED = "取得できず"
RESULTS = (
    RESULT_UPDATED, RESULT_NONE, RESULT_UNKNOWN,
    RESULT_NEEDS_CHECK, RESULT_FAILED,
)

INSTRUCTION = """あなたは企業の公式ページで株主優待の情報を確認する係です。

情報源は企業の公式ページ（会社のIR・株主優待ページ）だけです。
検索は公式ページの特定に必要な最小限にし、ニュースや集約サイト
（優待・株価・適時開示の集約サービス等）は見ないでください。
集約サイトの内容は使わないでください。

- 公式優待ページURLが入力済みの場合は、まずそのページを確認する。
  読めない、または優待の内容が書かれていない場合は、公式サイト内を
  探して優待の内容が書かれた公式ページを確認する
- 公式優待ページURLが空欄の場合は、公式サイト内を探して優待の
  内容が書かれた公式ページを確認する
- 優待内容は、内容・条件・必要な株数が分かる形で1行に短く書く
  （例：クオカード1,000円分（100株以上））。優待体感額は書かない
- 権利確定月は、優待の権利が確定する月をすべて書く（複数月可）
- 公式優待ページURLは、優待の内容が書かれた公式ページそのものの
  URLを書く（会社のトップページやIR一覧ではない）
- 入力済みの項目は、公式ページの内容と一致すれば入力済みの値を
  そのまま書き、食い違う場合だけ公式ページの値を書いて、
  食い違いの欄に項目名と公式ページの内容を書く。言い回しの違い
  だけでは食い違いにしない
- 「なし」と判定するのは、公式ページで株主優待制度が無いこと、
  または廃止されたことが明記されている場合だけにする。
  公式ページが見つからなかっただけでは「なし」にしない。
  その場合は「確認できず」とする
- 公式ページが見つからない、読めない、優待の有無が明記されて
  おらず判断できない場合は「確認できず」とし、理由を書く
- 分からない項目は推測で書かず「不明」と書く

回答は次の形式で書いてください。前置きや見出しは不要です。

判定：あり／なし／確認できず のいずれか
優待内容：優待の内容（分からなければ「不明」）
権利確定月：3月・9月 のように月を書く（分からなければ「不明」）
公式優待ページURL：公式ページのURL（分からなければ「不明」）
食い違い：なし（食い違う場合は項目名と公式ページの内容）
理由：判定の根拠を1行で（確認できずの場合はその理由）
"""

NO_CONNECTION_MESSAGE = (
    "優待情報を取得できませんでした。設定画面でモデル接続の"
    "「Webの情報を参照する」を有効にしてから、もう一度実行してください。"
)
SELECTED_CONNECTION_DELETED_MESSAGE = (
    "優待情報を取得できませんでした。選択したAI（モデル接続）"
    "が削除されているため使用できません。別のAIを選び直してから、"
    "もう一度実行してください。"
)
SELECTED_CONNECTION_DISABLED_MESSAGE = (
    "優待情報を取得できませんでした。選択したAI（モデル接続）"
    "の「Webの情報を参照する」が有効でないため使用できません。"
    "別のAIを選び直すか、設定画面で有効にしてから、"
    "もう一度実行してください。"
)
ALREADY_RUNNING_MESSAGE = (
    "AIでの優待情報取得を実行中です。終わってからもう一度実行してください。"
)
NO_TARGET_MESSAGE = (
    "対象の銘柄はありません。優待情報に空欄がある銘柄が"
    "できてから実行してください。"
)


class BenefitFetchError(Exception):
    """開始できない理由（利用者向け文言をそのまま持つ）。"""


# ---------------------------------------------------------------- 対象

_TARGET_WHERE = (
    " benefit_status NOT IN ('なし', '廃止')"
    " AND (benefit_desc IS NULL OR btrim(benefit_desc) = ''"
    " OR cardinality(benefit_record_months) = 0"
    " OR benefit_official_url IS NULL"
    " OR btrim(benefit_official_url) = '')"
)


def target_stocks(conn):
    """対象銘柄を銘柄コード順に返す（保有∪購入候補∪優待レコード）。

    母集団は一覧画面と同じ共通View（stock_list_view）で、優待行が
    無い保有・候補銘柄は「未設定」として対象になる。
    """
    rows = conn.execute(
        "SELECT code, COALESCE(name, '') AS name, benefit_status,"
        " benefit_desc, benefit_record_months, benefit_official_url"
        " FROM stock_list_view WHERE" + _TARGET_WHERE
        + " ORDER BY code"
    ).fetchall()
    return [dict(row) for row in rows]


def target_count(conn):
    """現在の対象銘柄数。"""
    return conn.execute(
        "SELECT COUNT(*) AS n FROM stock_list_view WHERE" + _TARGET_WHERE
    ).fetchone()["n"]


def benefit_fetch_connection_options(conn):
    """AI選択リストボックスの選択肢を表示用 dict の一覧で返す。

    登録済み接続をすべて設定画面の並び順に並べ、初期選択（「Webの
    情報を参照する」が有効な接続の先頭）に selected を付ける。
    Webの情報を参照しない接続は画面側で選択不可にする。
    """
    rows = conn.execute(
        "SELECT id, name, model, tools_enabled FROM ai_connections"
        " ORDER BY sort_order, id"
    ).fetchall()
    selected_id = next(
        (row["id"] for row in rows if row["tools_enabled"]), None)
    return [
        {**dict(row), "selected": row["id"] == selected_id}
        for row in rows
    ]


# ---------------------------------------------------------------- 解釈

def _field(text, label):
    match = re.search(
        rf"^{label}\s*[*_]*\s*[:：]\s*[*_]*\s*(.+?)\s*$",
        text, re.MULTILINE)
    return match.group(1).strip() if match else None


def _unknown(value):
    return value is None or value in ("", "不明", "なし", "-")


def _parse_months(value):
    if _unknown(value):
        return None
    months = [int(m) for m in re.findall(r"(\d{1,2})\s*月", value)]
    if not months:
        months = [int(m) for m in re.findall(r"\d{1,2}", value)]
    if not months or any(not 1 <= m <= 12 for m in months):
        raise ValueError("モデル回答の権利確定月を読み取れませんでした")
    return sorted(set(months))


def _parse_url(value):
    if _unknown(value):
        return None
    match = re.search(r"https?://[^\s)）\]]+", value)
    if match is None:
        raise ValueError(
            "モデル回答の公式優待ページURLを読み取れませんでした")
    url = match.group(0).rstrip("。、")
    parsed = urlparse(url)
    try:
        _ = parsed.port
        host = parsed.hostname
    except ValueError:
        host = None
    if not host or re.search(r"[\s<>\"\\]", url):
        raise ValueError(
            "モデル回答の公式優待ページURLを読み取れませんでした")
    # 集約サイト等の取得禁止先は、保存する前に機械的に止める。
    validate_fetch_not_blocked(host)
    return url


def parse_answer(answer):
    """モデル回答を解釈する。解釈不能は ValueError。

    戻り値は {judgment, desc, months, url, conflict, reason}。
    分からない項目は None、食い違いが無ければ conflict は None。
    """
    text = strip_control_chars(answer or "").strip()
    judgment = _field(text, "判定") or ""
    judgment = next(
        (value for value in ("確認できず", "あり", "なし")
         if judgment.startswith(value)), None)
    if judgment is None:
        raise ValueError("モデル回答から判定を読み取れませんでした")
    desc = _field(text, "優待内容")
    conflict = _field(text, "食い違い")
    return {
        "judgment": judgment,
        "desc": None if _unknown(desc) else desc,
        "months": _parse_months(_field(text, "権利確定月")),
        "url": _parse_url(_field(text, "公式優待ページURL")),
        "conflict": None if _unknown(conflict) else conflict,
        "reason": _field(text, "理由") or "",
    }


def build_messages(stock, today=None):
    """1銘柄分の依頼メッセージを組み立てる。"""
    today = today or datetime.now(JST).date()
    months = stock.get("benefit_record_months") or []
    context = (
        f"銘柄名: {stock.get('name') or ''}\n"
        f"銘柄コード: {stock['code']}\n"
        f"今日の日付: {today.isoformat()}\n"
        "入力済みの優待情報:\n"
        f"- 優待: {stock.get('benefit_status') or '未設定'}\n"
        f"- 優待内容: {stock.get('benefit_desc') or '（空欄）'}\n"
        "- 権利確定月: "
        + ("・".join(f"{m}月" for m in months) if months else "（空欄）")
        + "\n"
        "- 公式優待ページURL: "
        f"{stock.get('benefit_official_url') or '（空欄）'}\n"
    )
    return [
        {"role": "system", "content": INSTRUCTION},
        {"role": "user", "content": context + (
            "公式ページでこの銘柄の株主優待を確認してください。")},
    ]


def _run_model(connection, messages):
    """ツール往復付きでモデルを実行し、回答本文を返す。"""
    def timed_post_chat(conn, msgs, stats, tools=None, timeout=None,
                        is_cancelled=None, trace_label=None):
        started = time.monotonic()
        body = _post_chat(
            conn, msgs, tools=tools, timeout=timeout,
            is_cancelled=is_cancelled, extra_params=_EXTRA_PARAMS)
        return body, time.monotonic() - started

    answer, _count = run_with_tools(
        connection, messages, None, time.monotonic(),
        timed_post_chat=timed_post_chat,
        execute_tool=lambda name, args, consultation_id=None, phase=None:
            execute_tool(name, args, consultation_id=None, phase=phase),
        emit_event=emit_event,
        monotonic=time.monotonic,
        max_tool_rounds=effective_max_tool_rounds(
            connection.get("max_tool_rounds")),
        max_final_calculate_rounds=1,
        tool_definitions=_TOOL_DEFINITIONS,
        calculate_tool_definitions=CALCULATE_TOOL_DEFINITIONS,
    )
    return answer


def fetch_one_stock(connection, stock, today=None, run_model=None):
    """1銘柄を確認し、解釈済みの回答を返す。失敗は例外。"""
    run_model = run_model or _run_model
    answer = run_model(connection, build_messages(stock, today))
    return parse_answer(answer)


# ---------------------------------------------------------------- 反映

def _normalize_url(url):
    parsed = urlparse(url or "")
    return (
        parsed.scheme.lower(), (parsed.hostname or "").lower(),
        parsed.path.rstrip("/"), parsed.query)


def _current_benefit(conn, code):
    row = conn.execute(
        "SELECT benefit_status, benefit_desc, benefit_record_months,"
        " benefit_official_url FROM stock_list_view WHERE code = %s",
        (code,),
    ).fetchone()
    if row is None:
        return {"benefit_status": "未設定", "benefit_desc": None,
                "benefit_record_months": [],
                "benefit_official_url": None}
    return dict(row)


def _plan(current, parsed):
    """現在の値と公式ページの内容から、埋める項目と食い違いを決める。

    戻り値は (fills, conflicts)。fills は update_benefit へ渡す
    項目 dict、conflicts は食い違いの説明文の一覧。入力済みは
    上書きせず、食い違う項目は fills に入れない。
    """
    status = current["benefit_status"] or "未設定"
    desc = (current["benefit_desc"] or "").strip()
    months = list(current["benefit_record_months"] or [])
    url = (current["benefit_official_url"] or "").strip()
    fills = {}
    conflicts = []
    if parsed["conflict"]:
        conflicts.append(parsed["conflict"])
    if parsed["judgment"] == "なし":
        if status == "あり" or desc or months:
            conflicts.append(
                "公式ページでは優待なしと確認できましたが、"
                "入力済みの優待情報があります")
        elif status == "未設定":
            fills["benefit_status"] = "なし"
        return fills, conflicts
    if parsed["judgment"] != "あり":
        return fills, conflicts
    if status == "未設定":
        fills["benefit_status"] = "あり"
    elif status != "あり":
        conflicts.append(
            f"公式ページでは優待ありと確認できましたが、"
            f"入力済みの優待は「{status}」です")
        return fills, conflicts
    if parsed["desc"] and not desc:
        fills["benefit_desc"] = parsed["desc"]
    if parsed["months"]:
        if not months:
            fills["benefit_record_months"] = parsed["months"]
        elif sorted(months) != parsed["months"]:
            conflicts.append(
                "権利確定月は公式ページでは"
                + "・".join(f"{m}月" for m in parsed["months"])
                + "です")
    if parsed["url"]:
        if not url:
            fills["benefit_official_url"] = parsed["url"]
        elif _normalize_url(url) != _normalize_url(parsed["url"]):
            conflicts.append(
                f"公式優待ページURLは公式ページでは{parsed['url']}です")
    return fills, conflicts


_FILL_LABELS = (
    ("benefit_status", "優待"),
    ("benefit_desc", "優待内容"),
    ("benefit_record_months", "権利確定月"),
    ("benefit_official_url", "公式優待ページURL"),
)


def _result_of(parsed, fills, conflicts):
    if conflicts:
        return RESULT_NEEDS_CHECK
    if parsed["judgment"] == "なし" and fills:
        return RESULT_NONE
    if fills:
        return RESULT_UPDATED
    return RESULT_UNKNOWN


def _display_values(current, parsed, fills, conflicts):
    """結果表に出す優待内容・権利確定月・公式優待ページURL。

    基本は反映後の値とし、食い違う項目だけ公式ページの値を出す
    （何と食い違うかが見えるように）。
    """
    desc = fills.get("benefit_desc") or current["benefit_desc"]
    months = fills.get("benefit_record_months") or list(
        current["benefit_record_months"] or [])
    url = fills.get("benefit_official_url") or \
        current["benefit_official_url"]
    if conflicts and parsed["judgment"] == "あり":
        if parsed["desc"] and (current["benefit_desc"] or "").strip():
            desc = parsed["desc"]
        if parsed["months"] and current["benefit_record_months"]:
            months = parsed["months"]
        if parsed["url"] and (current["benefit_official_url"] or ""):
            url = parsed["url"]
    return desc, months, url


def _apply_and_record(conn, run_id, stock, parsed):
    """空欄だけを埋めて結果を保存する。結果ラベルを返す。"""
    current = _current_benefit(conn, stock["code"])
    fills, conflicts = _plan(current, parsed)
    if fills:
        update_benefit(conn, stock["code"], **fills)
    result = _result_of(parsed, fills, conflicts)
    desc, months, url = _display_values(current, parsed, fills, conflicts)
    detail = "／".join(conflicts)
    if not detail and result == RESULT_UNKNOWN:
        detail = parsed["reason"]
    filled = "・".join(
        label for key, label in _FILL_LABELS if key in fills)
    conn.execute(
        "INSERT INTO ai_benefit_fetch_items(run_id, code, name, result,"
        " filled_fields, benefit_desc, benefit_record_months,"
        " benefit_official_url, detail)"
        " VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)",
        (run_id, stock["code"], stock["name"], result, filled or None,
         strip_control_chars(desc), months, url,
         strip_control_chars(detail) or None),
    )
    return result


def _record_failure(conn, run_id, stock, error):
    current = _current_benefit(conn, stock["code"])
    conn.execute(
        "INSERT INTO ai_benefit_fetch_items(run_id, code, name, result,"
        " filled_fields, benefit_desc, benefit_record_months,"
        " benefit_official_url, detail)"
        " VALUES (%s, %s, %s, %s, NULL, %s, %s, %s, %s)",
        (run_id, stock["code"], stock["name"], RESULT_FAILED,
         current["benefit_desc"],
         list(current["benefit_record_months"] or []),
         current["benefit_official_url"],
         strip_control_chars(error) or None),
    )


# ---------------------------------------------------------------- 実行

def start_benefit_fetch(conn, now=None, connection_id=None):
    """実行レコードを作って返す。開始できなければ BenefitFetchError。

    connection_id 省略時は自動選択（tools_enabled=true の先頭、
    設定画面の並び順）。指定時はその接続だけを使い、表示後に削除／
    tools無効化されていたら別のAIへ切り替えず開始時エラーにする。
    対象が0銘柄のときも開始しない。
    """
    # 同時開始の競合を防ぐ（確認と挿入を同じトランザクションで直列化）
    conn.execute(
        "SELECT pg_advisory_xact_lock(hashtext('ai_benefit_fetch_start'))")
    running = conn.execute(
        "SELECT id FROM ai_benefit_fetch_runs WHERE status = 'running'"
        " ORDER BY id DESC LIMIT 1"
    ).fetchone()
    if running is not None:
        raise BenefitFetchError(ALREADY_RUNNING_MESSAGE)
    if connection_id is None:
        connection = conn.execute(
            "SELECT * FROM ai_connections WHERE tools_enabled"
            " ORDER BY sort_order, id LIMIT 1"
        ).fetchone()
        if connection is None:
            raise BenefitFetchError(NO_CONNECTION_MESSAGE)
    else:
        connection = conn.execute(
            "SELECT * FROM ai_connections WHERE id = %s",
            (connection_id,),
        ).fetchone()
        if connection is None:
            raise BenefitFetchError(SELECTED_CONNECTION_DELETED_MESSAGE)
        if not connection["tools_enabled"]:
            raise BenefitFetchError(SELECTED_CONNECTION_DISABLED_MESSAGE)
    total = target_count(conn)
    if total == 0:
        raise BenefitFetchError(NO_TARGET_MESSAGE)
    row = conn.execute(
        "INSERT INTO ai_benefit_fetch_runs(status, connection_id,"
        " connection_name, model, started_at, total_count)"
        " VALUES ('running', %s, %s, %s, %s, %s) RETURNING *",
        (connection["id"], connection["name"], connection["model"],
         now or datetime.now(timezone.utc), total),
    ).fetchone()
    conn.commit()
    emit_event(
        "ai_benefit_fetch.started", run_id=row["id"],
        connection_id=connection["id"], total_count=total)
    return row


def _finish_run(conn, run_id, status, error):
    conn.execute(
        "UPDATE ai_benefit_fetch_runs SET status = %s, error = %s,"
        " finished_at = %s WHERE id = %s AND status = 'running'",
        (status, strip_control_chars(error),
         datetime.now(timezone.utc), run_id),
    )
    conn.commit()


def run_benefit_fetch(run_id, today=None, fetch_one=None):
    """対象銘柄を順に確認し、結果を保存して実行を確定させる。

    1銘柄の失敗で全体を止めない。全銘柄が取得できなかったときだけ
    実行全体を失敗とし、対処が分かる文言を残す。
    """
    fetch_one = fetch_one or fetch_one_stock
    today = today or datetime.now(JST).date()
    try:
        with db() as conn:
            run = conn.execute(
                "SELECT * FROM ai_benefit_fetch_runs WHERE id = %s",
                (run_id,),
            ).fetchone()
            if run is None or run["status"] != "running":
                return
            connection = conn.execute(
                "SELECT * FROM ai_connections WHERE id = %s",
                (run["connection_id"],),
            ).fetchone()
            stocks = target_stocks(conn)
            conn.execute(
                "UPDATE ai_benefit_fetch_runs SET total_count = %s"
                " WHERE id = %s",
                (len(stocks), run_id),
            )
            conn.commit()
        if connection is None:
            raise RuntimeError(
                "モデル接続が削除されています。設定画面でモデル接続を"
                "確認してから、もう一度実行してください。")
        failures = 0
        first_error = None
        for stock in stocks:
            try:
                parsed = fetch_one(connection, stock, today)
            except Exception as e:
                failures += 1
                error = strip_control_chars(str(e)) or e.__class__.__name__
                if first_error is None:
                    first_error = error
                emit_event(
                    "ai_benefit_fetch.stock_failed", severity="ERROR",
                    run_id=run_id, code=stock["code"], reason=error)
                with db() as conn:
                    _record_failure(conn, run_id, stock, error)
                    conn.execute(
                        "UPDATE ai_benefit_fetch_runs"
                        " SET done_count = done_count + 1 WHERE id = %s",
                        (run_id,),
                    )
                    conn.commit()
                continue
            with db() as conn:
                _apply_and_record(conn, run_id, stock, parsed)
                conn.execute(
                    "UPDATE ai_benefit_fetch_runs"
                    " SET done_count = done_count + 1 WHERE id = %s",
                    (run_id,),
                )
                conn.commit()
        with db() as conn:
            if stocks and failures == len(stocks):
                _finish_run(conn, run_id, "failed", (
                    f"優待情報を取得できませんでした（{first_error}）。"
                    "モデルが起動しているか、設定画面のモデル接続を"
                    "確認してから、もう一度実行してください。"))
            else:
                _finish_run(conn, run_id, "succeeded", None)
        emit_event(
            "ai_benefit_fetch.finished", run_id=run_id,
            total_count=len(stocks), failure_count=failures)
    except Exception as e:
        reason = strip_control_chars(str(e)) or e.__class__.__name__
        logger.exception(
            "優待情報の取得に失敗しました run_id=%s", run_id)
        try:
            with db() as conn:
                _finish_run(conn, run_id, "failed", (
                    f"優待情報を取得できませんでした（{reason}）。"
                    "モデルが起動しているか、設定画面のモデル接続を"
                    "確認してから、もう一度実行してください。"))
        except Exception:
            logger.exception(
                "優待情報の取得の失敗確定に失敗しました run_id=%s",
                run_id)
        emit_event(
            "ai_benefit_fetch.failed", severity="ERROR",
            run_id=run_id, reason=reason)


def _jst_text(value):
    if value is None:
        return ""
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value.astimezone(JST).strftime("%Y/%m/%d %H:%M")


def _previous_finished_run(conn):
    """前回完了した実行（終了済みの直近）を表示用 dict で返す。"""
    row = conn.execute(
        "SELECT finished_at, done_count, total_count"
        " FROM ai_benefit_fetch_runs"
        " WHERE status <> %s AND finished_at IS NOT NULL"
        " ORDER BY id DESC LIMIT 1",
        ("running",),
    ).fetchone()
    if row is None:
        return None
    return {
        "finished_at_text": _jst_text(row["finished_at"]),
        "done_count": row["done_count"] or 0,
        "total_count": row["total_count"] or 0,
    }


def latest_benefit_fetch(conn, now=None):
    """直近の実行と結果を表示用 dict で返す。未実行なら None。"""
    run = conn.execute(
        "SELECT * FROM ai_benefit_fetch_runs ORDER BY id DESC LIMIT 1"
    ).fetchone()
    if run is None:
        return None
    rows = conn.execute(
        "SELECT * FROM ai_benefit_fetch_items WHERE run_id = %s"
        " ORDER BY id",
        (run["id"],),
    ).fetchall()
    items = []
    summary = {result: 0 for result in RESULTS}
    for row in rows:
        item = dict(row)
        item["benefit_record_months"] = list(
            item["benefit_record_months"] or [])
        items.append(item)
        if item["result"] in summary:
            summary[item["result"]] += 1
    started = run["started_at"]
    if started is not None and started.tzinfo is None:
        started = started.replace(tzinfo=timezone.utc)
    now = now or datetime.now(timezone.utc)
    return {
        "id": run["id"],
        "status": run["status"],
        "error": run["error"],
        "connection_name": run["connection_name"],
        "model": run["model"],
        "total_count": run["total_count"] or 0,
        "done_count": run["done_count"] or 0,
        "started_at_text": _jst_text(started),
        "previous": _previous_finished_run(conn),
        "started_epoch_ms": (
            int(started.timestamp() * 1000) if started else None),
        "elapsed_clock_text": format_elapsed_clock(
            (now - started).total_seconds() if started else 0),
        "items": items,
        "summary": summary,
        "target_count": target_count(conn),
    }
