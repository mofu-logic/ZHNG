"""保有株のニュースの取得（Issue #359）。

所有銘柄について、公式IRの直近1日の発表を手動実行で確認する
定型機能。2段構えで、1段目はモデルが公式IR一覧だけを確認して
インパクト／サマリ／PDFリンクを返し、インパクト中以上のときだけ
2段目で開示PDFをプログラム側で取得（既存 web_fetch 実体）して
短い生成で数値・理由を足す。集約サイトの数値は使わない。

設計判断（Issue #359 本実装）:
- reasoning_effort は接続設定に追加せず、この機能用に medium 固定。
  検証で medium が「1銘柄1〜2分」の目標内だったことと、接続設定は
  AI相談の生成パラメータの置き場であり、定型機能の内部調整を
  利用者設定に増やさないため。
- 指示文はスキル（ai_skills）参照ではなくアプリ内蔵。手動実行の
  定型機能で、出力形式の機械判定と対になっているため、利用者が
  編集して形式が崩れる経路を作らない。
- 結果は ai_ir_check_runs / ai_ir_check_items に保存し、サマリー
  再表示で前回結果と実行日時が見える。特筆なしの銘柄は保存しない
  （表示対象外のため）。失敗した銘柄は error 付きで保存する。
- 公式IR一覧URLは銘柄ごとに ai_ir_list_urls へ保持する（Issue
  #665）。次回からは保存済みURLをプログラム側で先に取得して成否を
  判定し、成功したらモデルへ先に渡す。一時障害の1回目は探し直さず
  その回の失敗として記録し、2回連続（404／410はその場）で探し直す。
  置き換えは新しいURLを取得確認できた時点だけ行い、古いURLは
  それまで消さない。保存済みURLの取得成功時にモデルが別URLを
  返しても無視する（リダイレクト成功時も保存URLは変えない）。
  静的取得が403で描画取得で読めたURLは fetch_via_renderer を
  立てて保存し、次回以降は最初から描画取得を使う（Issue #739）。
  URLが置き換わったら新しいURLで成功したルートを記録し直す。

配当予想の記録（Issue #538 第一段階）もこの経路に接続する。
1段目で配当に関係すると判定した開示はインパクト低でも開示PDFを
読み、インパクト中以上は現行どおりPDFを読む中で配当も抜く。
抽出・検証・記録の実体は core.ir_dividend_forecast（発見以外の
共通部分）で、ここは発見（候補の組み立て）だけを持つ。記録だけ
で表示・計算には使わず、抽出失敗でニュース自体を失敗させない。

回答本文・APIキーはログに出さない。
"""
import logging
import re
import time
from datetime import date, datetime, timedelta, timezone

from app.config import JST
from app.core import ir_dividend_forecast as _dividend
from app.core.ai_chat_client import _extract_answer
from app.core.ai_chat_client import post_chat as _post_chat
from app.core.ai_consultation_display import format_elapsed_clock
from app.core.ai_consultation_runner import run_with_tools
from app.core.ai_settings import effective_max_tool_rounds
from app.core.ai_tool_definitions import (
    CALCULATE_TOOL_DEFINITIONS,
    TOOL_DEFINITIONS,
)
from app.core.ai_tools import (
    execute_tool, web_fetch, web_fetch_with_fetch_route)
from app.db import db
from app.observability import emit_event
from app.text_sanitize import strip_control_chars

logger = logging.getLogger(__name__)

REASONING_EFFORT = "medium"
_EXTRA_PARAMS = {"reasoning_effort": REASONING_EFFORT}

# 1段目で使えるツールは Web 検索とページ取得だけに絞る
# （EDINET・国債・calculate は一覧確認には要らない）。
_STAGE1_TOOL_DEFINITIONS = [
    definition for definition in TOOL_DEFINITIONS
    if definition["function"]["name"] in ("web_search", "web_fetch")
]

STAGE1_INSTRUCTION = """あなたは企業の公式IR発表を確認する係です。

情報源は企業の公式IRサイトだけです。検索は公式IRページの特定に
必要な最小限にし、ニュースや集約サイト（株価・適時開示の集約
サービス等）は見ないでください。集約サイトの数値は使わないで
ください。

- 公式IRの一覧ページで、対象期間（今日と前日）の発表を確認する
- 一覧の最新項目の日付が対象期間より前なら、それは対象外として
  「特筆なし」とし、確認した一覧URLも書く。古い発表を拾わない
- 一覧確認までで止める。発表の本文・開示PDFは開かない。
  数値は書かない
- PDFの直接リンクを探すための検索はしない（リンク取得は
  プログラム側で行う）。一覧ページの取得結果にリンク一覧が
  付いている場合は、そこから開示PDFへの直接リンクを選んでよい
- 対象期間に配当に関係する発表（配当予想の修正、剰余金の配当など、
  見出しから配当に関係すると分かるもの）があれば、インパクトが
  低くても「特筆なし」にせず、配当候補として1件1行で書く。
  複数あれば複数行書く。無ければ「配当候補：なし」と書く
- 配当候補の見出しは一覧の表記そのまま、開示日は一覧の日付、
  PDFはリンク一覧から選んだ開示PDFへの直接リンクを書く
  （分からなければ「なし」）
- 発表が無ければ、「特筆なし」と一覧URLと配当候補の3行だけ書いて
  終わる。背景・不足情報・暫定判断は書かない

特筆なし
一覧URL：確認した公式IR一覧ページのURL
配当候補：なし

- 発表がある場合は次の形式で書く。インパクトは見出しから判断する

インパクト：高/中/低
サマリ：発表の要旨を1行で
一覧URL：確認した公式IR一覧ページのURL
PDF：開示PDFへの直接リンク（分からなければ「なし」）
配当候補：見出し | 開示日（YYYY-MM-DD、不明なら「不明」） | 開示PDFへの直接リンク（分からなければ「なし」）

- 売買の推奨はしない
"""

_STAGE2_SYSTEM = (
    "あなたは開示文書から要点を抜く係です。渡された本文にある数値と"
    "理由だけを使い、本文にない数値は書かないでください。"
)
_STAGE2_REQUEST = (
    "次の開示本文から、修正前→修正後の数値（売上高・営業利益・"
    "経常利益・純利益・配当など該当するもの）と理由を、1〜2文で"
    "短く書いてください。見出しや前置きは不要です。\n\n"
)
_PDF_TEXT_LIMIT = 12000
_PDF_TEXT_MIN = 100

NO_CONNECTION_MESSAGE = (
    "保有株のニュースを取得できませんでした。設定画面でモデル接続の"
    "「Webの情報を参照する」を有効にしてから、もう一度実行してください。"
)
SELECTED_CONNECTION_DELETED_MESSAGE = (
    "保有株のニュースを取得できませんでした。選択したAI（モデル接続）"
    "が削除されているため使用できません。別のAIを選び直してから、"
    "もう一度実行してください。"
)
SELECTED_CONNECTION_DISABLED_MESSAGE = (
    "保有株のニュースを取得できませんでした。選択したAI（モデル接続）"
    "の「Webの情報を参照する」が有効でないため使用できません。"
    "別のAIを選び直すか、設定画面で有効にしてから、"
    "もう一度実行してください。"
)
ALREADY_RUNNING_MESSAGE = (
    "保有株のニュースの取得を実行中です。終わってからもう一度実行してください。"
)


class IrCheckError(Exception):
    """開始できない理由（利用者向け文言をそのまま持つ）。"""


_LIST_URL_RE = re.compile(r"一覧URL[:：]\s*(https?://[^\s)）]+)")


def _extract_list_url(answer):
    """回答から一覧URLを取り出す。特筆なしのときも拾う（#665）。"""
    match = _LIST_URL_RE.search(answer or "")
    return match.group(1) if match else None


def _parse_dividend_candidates(text):
    """1段目回答の配当候補行を候補 dict の一覧にする（Issue #538）。

    形式は「配当候補：見出し | 開示日 | PDF URL」の1件1行。
    「配当候補：なし」は候補なし。開示日・PDFが不明な候補も
    そのまま返し、記録側で理由付きの失敗として残す。
    """
    candidates = []
    for match in re.finditer(r"^配当候補[:：]\s*+(.+)$", text, re.MULTILINE):
        line = match.group(1).strip()
        if line == "なし":
            continue
        parts = [part.strip() for part in re.split(r"[|｜]", line)]
        headline = parts[0] if parts else ""
        disclosure_date = None
        if len(parts) > 1:
            try:
                disclosure_date = date.fromisoformat(parts[1])
            except ValueError:
                disclosure_date = None
        pdf_url = None
        if len(parts) > 2:
            pdf_match = re.search(
                r"https?://[^\s)）\]]+\.pdf[^\s)）\]]*",
                parts[2], re.IGNORECASE)
            pdf_url = pdf_match.group(0) if pdf_match else None
        if headline:
            candidates.append({
                "headline": headline,
                "disclosure_date": disclosure_date,
                "pdf_url": pdf_url,
            })
    return candidates


def parse_stage1_full(answer):
    """1段目の回答を解釈し、ニュース項目と配当候補を分けて返す。

    戻り値は {"item": 項目 dict または None（特筆なし）,
    "dividend_candidates": 配当候補の一覧, "list_url": 一覧URL}。
    特筆なしでも配当候補が書かれていれば拾う（配当開示は
    インパクト低でも記録対象のため、ニュース表示とは別に扱う）。
    解釈不能は ValueError。
    """
    text = (answer or "").strip()
    candidates = _parse_dividend_candidates(text)
    list_url = _extract_list_url(text)
    impact_match = re.search(r"インパクト[:：]\s*(高|中|低)", text)
    if impact_match is None:
        if "特筆なし" in text:
            return {"item": None, "dividend_candidates": candidates,
                    "list_url": list_url}
        raise ValueError(
            "モデル回答からインパクトを読み取れませんでした")
    summary_match = re.search(r"サマリ[:：]\s*(.+)", text)
    pdf_match = re.search(
        r"PDF[:：]\s*(https?://[^\s)）\]]+\.pdf[^\s)）\]]*)",
        text, re.IGNORECASE)
    item = {
        "impact": impact_match.group(1),
        "summary": summary_match.group(1).strip() if summary_match else "",
        "list_url": list_url,
        "pdf_url": pdf_match.group(1) if pdf_match else None,
        "dividend_candidates": candidates,
    }
    return {"item": item, "dividend_candidates": candidates,
            "list_url": list_url}


def parse_stage1(answer):
    """1段目の回答を解釈する。特筆なしは None、解釈不能は ValueError。

    「特筆なし」は後ろに説明が付いても判定できるよう、インパクト行が
    無く「特筆なし」を含む回答は特筆なしとして扱う。

    本番の呼び出し元は無い（本番経路は parse_stage1_full を使う）。
    解釈の仕様をテストで固定する入口として残す薄いラッパー（#971）。
    """
    return parse_stage1_full(answer)["item"]


def extract_pdf_links(text):
    """取得テキスト（リンク一覧付記を含む）からPDFリンクを順に返す。"""
    links = []
    for url in re.findall(
            r"https?://[^\s)）\]]+\.pdf(?:\?[^\s)）\]]*)?",
            text or "", re.IGNORECASE):
        if url not in links:
            links.append(url)
    return links


def _stage1_messages(code, name, today, saved_url=None):
    yesterday = today - timedelta(days=1)
    context = (
        f"銘柄名: {name}\n"
        f"銘柄コード: {code}\n"
        f"今日の日付: {today.isoformat()}\n"
        f"対象期間: 直近1日（{yesterday.isoformat()}〜"
        f"{today.isoformat()}、今日と前日）\n"
    )
    if saved_url:
        context += (
            f"保存済みの公式IR一覧URL: {saved_url}\n"
            "まず保存済みのこの一覧ページを確認してください。\n"
        )
    return [
        {"role": "system", "content": STAGE1_INSTRUCTION},
        {"role": "user", "content": context + (
            "公式IR一覧で対象期間の発表だけを確認してください。")},
    ]


def _run_stage1(connection, messages):
    """ツール往復付きで1段目を実行し、回答本文を返す。"""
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
        tool_definitions=_STAGE1_TOOL_DEFINITIONS,
        calculate_tool_definitions=CALCULATE_TOOL_DEFINITIONS,
    )
    return answer


def _find_pdf_url(parsed, fetch_text):
    """PDF直接リンクを決める。無ければ一覧ページから機械的に拾う。

    一覧ページは新しい順に並ぶ前提で、リンク一覧の先頭のPDFを採る。
    取得に失敗したら None（数値未確認として明記する側に倒す）。
    """
    if parsed["pdf_url"]:
        return parsed["pdf_url"]
    if not parsed["list_url"]:
        return None
    try:
        links = extract_pdf_links(fetch_text(parsed["list_url"]))
    except Exception:
        logger.warning(
            "IR一覧ページからPDFリンクを取得できませんでした",
            exc_info=True)
        return None
    return links[0] if links else None


def _fetch_pdf_cached(pdf_url, fetch_text, pdf_texts):
    """PDF本文を取得し、要約と配当抽出で共有できるよう控える。

    戻り値は (本文, 失敗理由)。成功時は失敗理由が None。
    """
    if pdf_url not in pdf_texts:
        try:
            pdf_texts[pdf_url] = (fetch_text(pdf_url), None)
        except Exception as e:
            logger.warning(
                "開示PDFを取得できませんでした: %s", e.__class__.__name__)
            reason = strip_control_chars(str(e)) or e.__class__.__name__
            pdf_texts[pdf_url] = (None, reason)
    return pdf_texts[pdf_url]


def _stage2_content(connection, pdf_url, fetch_text, post_chat_fn,
                    pdf_texts=None):
    """開示PDFを読んで内容行を作る。読めなければ数値未確認と明記。"""
    if not pdf_url:
        return "数値未確認（開示PDFへの直接リンクが得られませんでした）"
    pdf_text, error = _fetch_pdf_cached(
        pdf_url, fetch_text, pdf_texts if pdf_texts is not None else {})
    if error is not None or len((pdf_text or "").strip()) < _PDF_TEXT_MIN:
        return "数値未確認（開示PDF本文を取得できませんでした）"
    messages = [
        {"role": "system", "content": _STAGE2_SYSTEM},
        {"role": "user",
         "content": _STAGE2_REQUEST + pdf_text[:_PDF_TEXT_LIMIT]},
    ]
    try:
        body = post_chat_fn(
            connection, messages, extra_params=_EXTRA_PARAMS)
        return _extract_answer(body).strip()
    except Exception as e:
        logger.warning(
            "開示PDFの要約生成に失敗しました: %s", e.__class__.__name__)
        return "数値未確認（開示PDFの内容を生成できませんでした）"


def _dividend_candidates_for(parsed, main_pdf_url):
    """記録対象の配当候補を組み立てる（発見はこの経路の担当）。

    1段目で配当関係と判定した候補に加え、インパクト中以上で
    PDFを読む発表は、その中で配当も抜くため候補に足す。配当候補が
    1件だけでPDFが不明な場合は、発表本体のPDFがその開示とみなす。
    """
    candidates = [dict(c) for c in parsed.get("dividend_candidates", [])]
    if parsed["impact"] in ("高", "中") and main_pdf_url:
        if any(c["pdf_url"] == main_pdf_url for c in candidates):
            pass
        elif len(candidates) == 1 and not candidates[0]["pdf_url"]:
            candidates[0]["pdf_url"] = main_pdf_url
        else:
            candidates.append({
                "headline": parsed["summary"],
                "disclosure_date": None,
                "pdf_url": main_pdf_url,
            })
    return candidates


def _record_dividend_candidates(connection, code, candidates, list_url,
                                run_id, today, fetch_text, post_chat_fn,
                                pdf_texts=None):
    """配当候補を共通の抽出・検証・記録へ渡す（Issue #538）。

    記録の失敗で保有株のニュース自体を失敗させない。候補ごとの
    失敗は理由付きで記録され、記録自体が失敗した場合もここで
    止めてログとイベントに残す。
    """
    pdf_texts = pdf_texts if pdf_texts is not None else {}
    seen = set()
    for candidate in candidates:
        identity = candidate["pdf_url"] or (
            candidate["headline"], candidate["disclosure_date"])
        if identity in seen:
            continue
        seen.add(identity)
        pdf_text = pdf_fetch_error = None
        if candidate["pdf_url"] in pdf_texts:
            pdf_text, pdf_fetch_error = pdf_texts[candidate["pdf_url"]]
        try:
            _dividend.process_candidate(
                connection,
                {
                    "code": code,
                    "disclosure_date": candidate["disclosure_date"],
                    "headline": candidate["headline"],
                    "list_url": list_url,
                    "pdf_url": candidate["pdf_url"],
                    "discovery_route": _dividend.ROUTE_SUMMARY_NEWS,
                    "discovery_run_id": run_id,
                },
                today=today, fetch_text=fetch_text,
                post_chat=post_chat_fn,
                pdf_text=pdf_text, pdf_fetch_error=pdf_fetch_error)
        except Exception as e:
            logger.warning(
                "配当予想の記録に失敗しました: %s", e.__class__.__name__,
                exc_info=True)
            emit_event(
                "ir_dividend_forecast.record_failed", severity="ERROR",
                run_id=run_id, code=code,
                reason=strip_control_chars(str(e)) or e.__class__.__name__)


def _item_from_parsed(connection, parsed, fetch_text, post_chat_fn,
                      list_text=None, list_fetch_failed=False,
                      code=None, run_id=None, today=None, list_url=None):
    """発表ありの解釈結果から表示対象 item を作る。

    list_text はプログラム側で取得済みの一覧ページ本文。渡された
    場合はPDFリンクをそこから拾い、一覧を再取得しない。
    list_fetch_failed は一覧URLの取得確認に失敗した印で、その場合も
    一覧の再取得はしない（PDF直接リンクがあればそちらを使う）。
    run_id が渡された実行では、配当候補の記録も行う（Issue #538。
    表示は変えず、抽出失敗でも item は従来どおり返す）。
    """
    item = {
        "impact": parsed["impact"],
        "summary": parsed["summary"],
        "content": None,
        "pdf_url": parsed["pdf_url"],
    }
    pdf_texts = {}
    if parsed["impact"] in ("高", "中"):
        if not item["pdf_url"]:
            if list_text is not None:
                links = extract_pdf_links(list_text)
                item["pdf_url"] = links[0] if links else None
            elif list_fetch_failed:
                item["pdf_url"] = None
            else:
                item["pdf_url"] = _find_pdf_url(parsed, fetch_text)
        item["content"] = _stage2_content(
            connection, item["pdf_url"], fetch_text, post_chat_fn,
            pdf_texts=pdf_texts)
    if run_id is not None and code is not None:
        _record_dividend_candidates(
            connection, code,
            _dividend_candidates_for(parsed, item["pdf_url"]),
            list_url or parsed["list_url"], run_id, today,
            fetch_text, post_chat_fn, pdf_texts=pdf_texts)
    return item


def check_one_stock(connection, code, name, today, *, run_stage1=None,
                    fetch_text=None, post_chat=None, run_id=None):
    """1銘柄を確認し、表示対象なら item dict、特筆なしなら None。

    一覧URLの保持（#665）は含まない素の確認。保持込みの経路は
    _check_one_with_saved_url。1段目の失敗は例外として呼び出し側へ
    返す（銘柄単位で記録する）。run_id を渡したときだけ配当候補の
    記録（#538）も行う。

    本番の呼び出し元は無い。run_stage1／fetch_text／post_chat の
    差し替え境界で1銘柄確認の振る舞いをテストする入口として残す
    （#971）。
    """
    run_stage1 = run_stage1 or _run_stage1
    fetch_text = fetch_text or web_fetch
    post_chat_fn = post_chat or _post_chat
    answer = run_stage1(
        connection, _stage1_messages(code, name, today))
    full = parse_stage1_full(answer)
    if full["item"] is None:
        if run_id is not None:
            _record_dividend_candidates(
                connection, code, full["dividend_candidates"],
                full["list_url"], run_id, today, fetch_text, post_chat_fn)
        return None
    return _item_from_parsed(
        connection, full["item"], fetch_text, post_chat_fn,
        code=code, run_id=run_id, today=today,
        list_url=full["list_url"])


def _load_saved_list_url(code):
    with db() as conn:
        return conn.execute(
            "SELECT * FROM ai_ir_list_urls WHERE code = %s", (code,)
        ).fetchone()


def _record_saved_list_url_success(code, fetch_via_renderer):
    with db() as conn:
        conn.execute(
            "UPDATE ai_ir_list_urls SET consecutive_failures = 0,"
            " last_success_at = %s, fetch_via_renderer = %s"
            " WHERE code = %s",
            (datetime.now(timezone.utc), fetch_via_renderer, code))
        conn.commit()


def _record_saved_list_url_failure(code, failures):
    with db() as conn:
        conn.execute(
            "UPDATE ai_ir_list_urls SET consecutive_failures = %s"
            " WHERE code = %s",
            (failures, code))
        conn.commit()


def _save_list_url(code, list_url, fetch_via_renderer):
    """取得確認できた一覧URLを保存／置き換える（#665、#739）。

    fetch_via_renderer はそのURLで成功したルートの記録で、
    置き換え時は新しいURLのルートで上書きする。
    """
    now = datetime.now(timezone.utc)
    with db() as conn:
        conn.execute(
            "INSERT INTO ai_ir_list_urls(code, list_url, found_at,"
            " last_success_at, consecutive_failures,"
            " fetch_via_renderer)"
            " VALUES (%s, %s, %s, %s, 0, %s)"
            " ON CONFLICT (code) DO UPDATE SET"
            " list_url = EXCLUDED.list_url,"
            " found_at = EXCLUDED.found_at,"
            " last_success_at = EXCLUDED.last_success_at,"
            " consecutive_failures = 0,"
            " fetch_via_renderer = EXCLUDED.fetch_via_renderer",
            (code, list_url, now, now, fetch_via_renderer))
        conn.commit()


def _is_missing_page_error(error):
    """404／410（ページが無いと分かる失敗）かどうか。"""
    match = re.search(r"HTTP (\d{3})", str(error))
    return match is not None and match.group(1) in ("404", "410")


def _search_list_url_and_check(connection, code, name, today, run_id=None):
    """一覧URLを探して確認する（初回と探し直しの共通経路、#665）。

    見つかったURLはプログラム側で取得確認できたものだけ保存／
    置き換える。確認できなくてもその回の判定結果は残し、古いURLが
    あればそのまま残す。
    """
    answer = _run_stage1(connection, _stage1_messages(code, name, today))
    full = parse_stage1_full(answer)
    parsed = full["item"]
    list_url = _extract_list_url(answer)
    list_text = None
    list_fetch_failed = False
    if list_url:
        try:
            list_text, fetch_route = web_fetch_with_fetch_route(
                list_url)
        except Exception:
            list_fetch_failed = True
            logger.warning(
                "見つかった公式IR一覧URLを取得確認できませんでした",
                exc_info=True)
        else:
            _save_list_url(
                code, list_url, fetch_route == "renderer")
    if parsed is None:
        if run_id is not None:
            _record_dividend_candidates(
                connection, code, full["dividend_candidates"],
                list_url, run_id, today, web_fetch, _post_chat)
        return None
    return _item_from_parsed(
        connection, parsed, web_fetch, _post_chat,
        list_text=list_text, list_fetch_failed=list_fetch_failed,
        code=code, run_id=run_id, today=today, list_url=list_url)


def _check_one_with_saved_url(connection, code, name, today, run_id=None):
    """一覧URLの保持込みで1銘柄を確認する（#665）。

    保存済みURLがあればプログラム側で先に取得して成否を判定する。
    成功したら連続失敗回数を戻して最終取得日時を更新し、保存済み
    URLをモデルへ先に渡す（モデルが別URLを返しても無視する）。
    一時障害の1回目は探し直さずその回の失敗として例外を返す。
    2回連続、または404／410のときはその場で探し直す。
    """
    saved = _load_saved_list_url(code)
    if saved is None:
        return _search_list_url_and_check(
            connection, code, name, today, run_id=run_id)
    try:
        # フラグが立っていたら最初から描画取得を使う（#739）。
        list_text, fetch_route = web_fetch_with_fetch_route(
            saved["list_url"],
            prefer_rendered=bool(saved["fetch_via_renderer"]))
    except Exception as e:
        failures = (saved["consecutive_failures"] or 0) + 1
        _record_saved_list_url_failure(code, failures)
        if _is_missing_page_error(e) or failures >= 2:
            return _search_list_url_and_check(
                connection, code, name, today, run_id=run_id)
        reason = strip_control_chars(str(e)) or e.__class__.__name__
        raise RuntimeError(
            "保存済みの公式IR一覧URLを取得できませんでした"
            f"（{reason}）。一時的な障害の可能性があるため探し直さず、"
            "次回実行時に再試行します。") from e
    _record_saved_list_url_success(code, fetch_route == "renderer")
    answer = _run_stage1(
        connection,
        _stage1_messages(code, name, today, saved_url=saved["list_url"]))
    full = parse_stage1_full(answer)
    if full["item"] is None:
        if run_id is not None:
            _record_dividend_candidates(
                connection, code, full["dividend_candidates"],
                saved["list_url"], run_id, today, web_fetch, _post_chat)
        return None
    return _item_from_parsed(
        connection, full["item"], web_fetch, _post_chat,
        list_text=list_text, code=code, run_id=run_id, today=today,
        list_url=saved["list_url"])


def _owned_stocks(conn):
    return conn.execute(
        "SELECT h.code AS code, COALESCE(s.name, '') AS name"
        " FROM holdings h LEFT JOIN stocks s ON s.code = h.code"
        " WHERE h.shares > 0"
        " GROUP BY h.code, s.name ORDER BY h.code"
    ).fetchall()


def ir_check_connection_options(conn):
    """AI選択リストボックスの選択肢を表示用 dict の一覧で返す。

    登録済み接続をすべて設定画面の並び順に並べ、初期選択（現行の
    自動選択と同じ「Webの情報を参照する」が有効な接続の先頭）に
    selected を付ける（Issue #663）。選択はその実行だけに使い、
    ここでは何も保存しない。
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


def start_ir_check(conn, now=None, connection_id=None):
    """実行レコードを作って返す。開始できなければ IrCheckError。

    connection_id 省略時は現行の自動選択（tools_enabled=true の
    先頭、設定画面の並び順）。指定時はその接続だけを使い、表示後に削除／
    tools無効化されていたら別のAIへ切り替えず開始時エラーにする
    （Issue #663）。
    """
    # 同時開始の競合を防ぐ（確認と挿入を同じトランザクションで直列化）
    conn.execute(
        "SELECT pg_advisory_xact_lock(hashtext('ai_ir_check_start'))")
    running = conn.execute(
        "SELECT id FROM ai_ir_check_runs WHERE status = 'running'"
        " ORDER BY id DESC LIMIT 1"
    ).fetchone()
    if running is not None:
        raise IrCheckError(ALREADY_RUNNING_MESSAGE)
    if connection_id is None:
        connection = conn.execute(
            "SELECT * FROM ai_connections WHERE tools_enabled"
            " ORDER BY sort_order, id LIMIT 1"
        ).fetchone()
        if connection is None:
            raise IrCheckError(NO_CONNECTION_MESSAGE)
    else:
        connection = conn.execute(
            "SELECT * FROM ai_connections WHERE id = %s",
            (connection_id,),
        ).fetchone()
        if connection is None:
            raise IrCheckError(SELECTED_CONNECTION_DELETED_MESSAGE)
        if not connection["tools_enabled"]:
            raise IrCheckError(SELECTED_CONNECTION_DISABLED_MESSAGE)
    row = conn.execute(
        "INSERT INTO ai_ir_check_runs(status, connection_id,"
        " connection_name, model, started_at)"
        " VALUES ('running', %s, %s, %s, %s) RETURNING *",
        (connection["id"], connection["name"], connection["model"],
         now or datetime.now(timezone.utc)),
    ).fetchone()
    conn.commit()
    emit_event(
        "ai_ir_check.started", run_id=row["id"],
        connection_id=connection["id"])
    return row


def _save_item(conn, run_id, code, name, item, error):
    conn.execute(
        "INSERT INTO ai_ir_check_items(run_id, code, name, impact,"
        " summary, content, pdf_url, error)"
        " VALUES (%s, %s, %s, %s, %s, %s, %s, %s)",
        (run_id, code, name,
         item["impact"] if item else None,
         strip_control_chars(item["summary"]) if item else None,
         strip_control_chars(item["content"]) if item else None,
         item["pdf_url"] if item else None,
         strip_control_chars(error)),
    )
    conn.commit()


def _finish_run(conn, run_id, status, error):
    conn.execute(
        "UPDATE ai_ir_check_runs SET status = %s, error = %s,"
        " finished_at = %s WHERE id = %s AND status = 'running'",
        (status, strip_control_chars(error),
         datetime.now(timezone.utc), run_id),
    )
    conn.commit()


def run_ir_check(run_id, today=None, check_one=None):
    """所有銘柄を順に確認し、結果を保存して実行を確定させる。

    1銘柄の失敗で全体を止めない。全銘柄が失敗したときだけ実行全体を
    失敗とし、対処が分かる文言を残す（モデル停止時の表示）。
    """
    if check_one is None:
        def check_one(connection, code, name, today):
            return _check_one_with_saved_url(
                connection, code, name, today, run_id=run_id)
    today = today or datetime.now(JST).date()
    try:
        with db() as conn:
            run = conn.execute(
                "SELECT * FROM ai_ir_check_runs WHERE id = %s",
                (run_id,),
            ).fetchone()
            if run is None or run["status"] != "running":
                return
            connection = conn.execute(
                "SELECT * FROM ai_connections WHERE id = %s",
                (run["connection_id"],),
            ).fetchone()
            stocks = _owned_stocks(conn)
            conn.execute(
                "UPDATE ai_ir_check_runs SET total_count = %s"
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
            item, error = None, None
            try:
                item = check_one(
                    connection, stock["code"], stock["name"], today)
            except Exception as e:
                failures += 1
                error = strip_control_chars(str(e)) or e.__class__.__name__
                if first_error is None:
                    first_error = error
                emit_event(
                    "ai_ir_check.stock_failed", severity="ERROR",
                    run_id=run_id, code=stock["code"], reason=error)
            with db() as conn:
                if item is not None or error is not None:
                    _save_item(
                        conn, run_id, stock["code"], stock["name"],
                        item, error)
                conn.execute(
                    "UPDATE ai_ir_check_runs"
                    " SET done_count = done_count + 1 WHERE id = %s",
                    (run_id,),
                )
                conn.commit()
        with db() as conn:
            if stocks and failures == len(stocks):
                _finish_run(conn, run_id, "failed", (
                    f"保有株のニュースを取得できませんでした（{first_error}）。"
                    "モデルが起動しているか、設定画面のモデル接続を"
                    "確認してから、もう一度実行してください。"))
            else:
                _finish_run(conn, run_id, "succeeded", None)
        emit_event(
            "ai_ir_check.finished", run_id=run_id,
            total_count=len(stocks), failure_count=failures)
    except Exception as e:
        reason = strip_control_chars(str(e)) or e.__class__.__name__
        logger.exception("IR発表の取得に失敗しました run_id=%s", run_id)
        try:
            with db() as conn:
                _finish_run(conn, run_id, "failed", (
                    f"保有株のニュースを取得できませんでした（{reason}）。"
                    "モデルが起動しているか、設定画面のモデル接続を"
                    "確認してから、もう一度実行してください。"))
        except Exception:
            logger.exception(
                "IR発表の取得の失敗確定に失敗しました run_id=%s", run_id)
        emit_event(
            "ai_ir_check.failed", severity="ERROR",
            run_id=run_id, reason=reason)


def _jst_text(value):
    if value is None:
        return ""
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value.astimezone(JST).strftime("%Y/%m/%d %H:%M")


def _previous_finished_run(conn):
    """前回完了した実行（終了済みの直近）を表示用 dict で返す。

    「前回の実行」は今回実行中の開始時刻ではなく、前回完了した
    実行の完了時刻（finished_at）と銘柄数を指す（Issue #737）。
    終了済みが無ければ None。
    """
    row = conn.execute(
        "SELECT finished_at, done_count, total_count"
        " FROM ai_ir_check_runs"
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


def latest_ir_check(conn, now=None):
    """直近の実行と結果を表示用 dict で返す。未実行なら None。"""
    run = conn.execute(
        "SELECT * FROM ai_ir_check_runs ORDER BY id DESC LIMIT 1"
    ).fetchone()
    if run is None:
        return None
    rows = conn.execute(
        "SELECT * FROM ai_ir_check_items WHERE run_id = %s ORDER BY id",
        (run["id"],),
    ).fetchall()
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
        "items": [dict(r) for r in rows if r["error"] is None],
        "failures": [dict(r) for r in rows if r["error"] is not None],
    }
