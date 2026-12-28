"""企業IR開示から拾った配当予想の抽出・検証・記録（Issue #538）。

第一段階は記録だけを行い、表示・計算には使わない。実際の開示で
抽出の正確さの実績が取れたら、採用有効化の次段階で配当予想の
表示入口（core.dividend_forecast）の上書き層にする。日次
スナップショットの履歴は書き換えない。

発見経路ごとに違うのは「どの銘柄を、いつ、どこまで遡って見るか」
だけに閉じ、それ以外をここに共通化する。候補は次の形の dict で
渡す（サマリー「保有株のニュース」経路も、将来の専用巡回も同じ）:

- code: 銘柄コード
- disclosure_date: 開示日（分かれば date、分からなければ None）
- headline: 開示の見出し
- list_url: 発見した公式IR一覧ページのURL
- pdf_url: 開示PDFへの直接リンク（得られなければ None）
- discovery_route: 発見経路（ROUTE_SUMMARY_NEWS 等）
- discovery_run_id: 発見した実行のID（経路ごとの実行を指す）

記録は対象期間ごとに分ける（2026-12-27 決定）。1つの開示に
当期・翌期両方の配当予想があれば両方記録し、記録の同一性は
「開示＋対象期間」とする。同じ開示を2経路で見つけても期ごとに
二重記録せず、発見経路は来歴として期ごとの記録それぞれに残す。
訂正開示は別のPDFになるため新しい記録として積む。確定した記録
（recorded／undetermined／rejected）は再抽出しない。取得・抽出の
一時失敗（failed）は次回発見時に再抽出して更新する。

値の定義（2026-12-27 決定）:
- 採用段階での比較は同じ対象期間の中でだけ行う。今期の利回り・
  KPIの基準は今期値のままとし、来期値は別に持つ。記録には対象
  期間（期末日）を必ず持たせる。
- 特別配当・記念配当は年間額に含め、特別配は期ごとに別項目で
  記録する。
- 「未定」は値として採用せず従来値を残す。他の検証を通った
  未定は状態 undetermined として記録し、他の検証落ち
  （rejected）と区別する。未定であることは is_undetermined にも
  残すため、表示に含めるかどうかは採用段階でどちらにも倒せる。
- 無配明記は0円。期末分だけの開示を年間額として扱わない。
- 合計などの計算はモデルにさせずプログラム側で行う。

回答本文・APIキーはログに出さない。
"""
import hashlib
import json
import logging
import re
import unicodedata
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation
from urllib.parse import urlparse

from app.core.ai_chat_client import _extract_answer
from app.core.ai_web_fetch_blocklist import validate_fetch_not_blocked
from app.db import db
from app.observability import emit_event
from app.text_sanitize import strip_control_chars

logger = logging.getLogger(__name__)

ROUTE_SUMMARY_NEWS = "summary_news"

# 確定した記録の状態。再抽出しない（rejected のうち一覧URLが無い
# 候補で落としたものだけは、一覧URLを持つ候補で再評価する）。
_TERMINAL_STATUSES = ("recorded", "undetermined", "rejected")

# 保有株のニュースと同じく、この機能用に medium 固定（接続設定には
# 増やさない。理由は core.ai_ir_check の設計判断と同じ）。
_EXTRA_PARAMS = {"reasoning_effort": "medium"}

# 抽出に渡すPDF本文の上限。字数上限は安全上限・切り詰めのため
# チューニング設定の対象外（tuning.toml の冒頭コメント）。
_PDF_TEXT_LIMIT = 20000
_PDF_TEXT_MIN = 100

# 1開示に含まれる対象期間の上限。当期・翌期（中期計画で翌々期まで
# あっても収まる数）を超える抽出は、期の取り違えとして落とす。
_MAX_FORECASTS = 10

_EXTRACTION_SYSTEM = (
    "あなたは開示文書から配当予想を抜く係です。渡された本文にある"
    "値だけを使い、本文にない数値は書かないでください。"
)
_EXTRACTION_REQUEST = """次の開示本文から、配当予想を抜いてJSONだけを返してください。
説明文やコードフェンスは付けないでください。

{
  "found": 配当予想の記載があるか（true/false）,
  "company_code": 本文に銘柄コードの記載があればその文字列、無ければ null,
  "disclosure_date": 開示日 "YYYY-MM-DD"、特定できなければ null,
  "forecasts": [
    {
      "period_end_date": 対象期間の期末日 "YYYY-MM-DD"、特定できなければ null,
      "interim_dividend": 中間配当の額（1株あたり円、数値）、記載が無ければ null,
      "year_end_dividend": 期末配当の額（1株あたり円、数値）、記載が無ければ null,
      "annual_dividend": 年間配当の合計額（1株あたり円、数値）、明記が無ければ null,
      "special_dividend": 特別配当・記念配当の額（1株あたり円、数値）、無ければ null,
      "is_undetermined": 配当予想が「未定」と明記されているか（true/false）,
      "is_no_dividend": 無配と明記されているか（true/false）,
      "evidence": 根拠になった箇所の引用（本文の文言をそのまま写す）
    }
  ]
}

- forecasts には、配当予想を対象期間ごとに分けて全部書く。当期と
  翌期の両方の配当予想がある場合は、どちらか一方に絞らず、期ごとに
  1件ずつ書く。同じ対象期間を重複して書かない
- 修正開示では修正後の予想値だけを書く。修正前の値は書かない
- 中間配当は、年間合計の構成としての中間分を書く（実績・予想を問わない）。
  period_end_date は中間期末日ではなく事業年度の期末日を書く
- 年間配当の合計は、本文に明記がある場合だけ書く。自分で合計を
  計算して書かない（合計はプログラム側で計算する）
- 特別配当・記念配当は年間額に含まれるものとして、年間額とは別に
  special_dividend にもその額を書く
- 配当予想が「未定」の期は、その期の is_undetermined を true にし、
  金額は null にする
- evidence には、その期の数値・未定・無配の根拠になる文や表の行を、
  本文からそのまま写す。数値が複数箇所に分かれる場合は続けて写す

開示本文:
"""


def disclosure_key(candidate):
    """同じ開示を指す同一性キー。開示PDFのURLが正で、無ければ
    見出し・一覧URL・候補の開示日で代用する（失敗記録の重複防止）。
    記録の同一性はこのキーと対象期間の組で決まる。"""
    code = candidate["code"]
    if candidate.get("pdf_url"):
        material = f"pdf\0{code}\0{candidate['pdf_url']}"
    else:
        material = (
            f"headline\0{code}\0{candidate.get('list_url') or ''}\0"
            f"{candidate.get('headline') or ''}\0"
            f"{candidate.get('disclosure_date') or ''}")
    return f"{code}:{hashlib.sha256(material.encode()).hexdigest()}"


def _parse_date(value):
    if value is None or value == "":
        return None
    if isinstance(value, date):
        return value
    return date.fromisoformat(str(value).strip())


def _parse_amount(value):
    """金額を Decimal に寄せる。「未定」は (None, True) を返す。"""
    if value is None or value == "":
        return None, False
    if isinstance(value, bool):
        raise ValueError("金額が数値ではありません")
    if isinstance(value, str) and "未定" in value:
        return None, True
    try:
        return Decimal(str(value).replace(",", "").replace("円", "")), False
    except InvalidOperation as e:
        raise ValueError("金額が数値ではありません") from e


def _normalize_forecast(forecast):
    """対象期間1件分の抽出結果を検証用に整える。"""
    if not isinstance(forecast, dict):
        raise ValueError("対象期間ごとの抽出結果がオブジェクトではありません")
    normalized = {
        "period_end_date": _parse_date(forecast.get("period_end_date")),
        "is_undetermined": bool(forecast.get("is_undetermined")),
        "is_no_dividend": bool(forecast.get("is_no_dividend")),
        "evidence": strip_control_chars(
            str(forecast.get("evidence") or "")).strip(),
    }
    for field in ("interim_dividend", "year_end_dividend",
                  "annual_dividend", "special_dividend"):
        amount, undetermined = _parse_amount(forecast.get(field))
        normalized[field] = amount
        if undetermined:
            normalized["is_undetermined"] = True
    return normalized


def _normalize_extracted(extracted):
    """抽出結果（モデル回答または同形の dict）を検証用に整える。"""
    if not isinstance(extracted, dict):
        raise ValueError("抽出結果がオブジェクトではありません")
    forecasts = extracted.get("forecasts")
    if not isinstance(forecasts, list):
        raise ValueError("対象期間ごとの抽出結果が一覧ではありません")
    return {
        "found": bool(extracted.get("found")),
        "company_code": (
            str(extracted["company_code"]).strip()
            if extracted.get("company_code") else None),
        "disclosure_date": _parse_date(extracted.get("disclosure_date")),
        "forecasts": [_normalize_forecast(f) for f in forecasts],
    }


def parse_extraction_answer(answer):
    """モデルの回答から抽出JSONを取り出して整える。失敗は ValueError。"""
    text = (answer or "").strip()
    # コードフェンスの除去は文字列操作で行う（正規表現の選択肢と
    # アンカーの組み合わせを避ける、Issue #803）。先頭フェンス
    # （``` と任意の json と続く空白）と末尾フェンス（直前の空白
    # ごと）を外す点は従来と同じ。
    if text.startswith("```"):
        text = text[3:]
        if text.startswith("json"):
            text = text[4:]
        text = re.sub(r"^\s+", "", text)
    if text.endswith("```"):
        text = re.sub(r"\s+$", "", text[:-3])
    start, end = text.find("{"), text.rfind("}")
    if start < 0 or end <= start:
        raise ValueError("抽出結果のJSONが見つかりませんでした")
    try:
        payload = json.loads(text[start:end + 1])
    except json.JSONDecodeError as e:
        raise ValueError("抽出結果のJSONを読み取れませんでした") from e
    return _normalize_extracted(payload)


def _normalized_text(text):
    """照合用に表記揺れを吸収する（全角→半角、空白と桁区切り除去）。"""
    normalized = unicodedata.normalize("NFKC", text or "")
    return re.sub(r"[\s,、]", "", normalized)


def _amount_in_evidence(amount, evidence_normalized):
    """金額が根拠箇所に現れるか（25 と 25.00 の表記揺れを許す）。"""
    if amount == 0:
        return ("0" in evidence_normalized
                or "無配" in evidence_normalized)
    plain = format(amount.normalize(), "f")
    suffix = "0*" if "." in plain else r"(?:\.0+)?"
    pattern = rf"(?<![0-9.]){re.escape(plain)}{suffix}(?![0-9])"
    return re.search(pattern, evidence_normalized) is not None


def validate_extractions(candidate, extracted, pdf_text, today):
    """抽出値を対象期間ごとに検証し、記録する値の一覧を返す。

    機械的に確かめられる条件をすべて満たしたものだけ recorded と
    する。未定で他の条件を満たしたものは undetermined とし、条件を
    満たさないものは理由付きで rejected として記録だけ残す。
    いずれも採用段階までは表示・計算には使わない。対象期間の順
    （特定できないものは最後）に並べて返す。
    """
    try:
        values = _normalize_extracted(extracted)
    except (ValueError, TypeError) as e:
        return [_rejected(f"抽出値の形式が不正です（{e}）")]

    disclosure_date = (
        values["disclosure_date"] or candidate.get("disclosure_date"))
    if not values["found"]:
        return [_rejected(
            "配当予想の記載が見つかりませんでした",
            {"disclosure_date": disclosure_date})]
    if not values["forecasts"]:
        return [_rejected(
            "配当予想の対象期間ごとの記載が見つかりませんでした",
            {"disclosure_date": disclosure_date})]
    if len(values["forecasts"]) > _MAX_FORECASTS:
        return [_rejected(
            "配当予想の対象期間の数が多すぎます",
            {"disclosure_date": disclosure_date})]

    common_reasons = _common_reasons(candidate, values, disclosure_date,
                                     today)
    results = [
        _validate_forecast(forecast, disclosure_date, common_reasons,
                           pdf_text, conflict)
        for forecast, conflict in _dedupe_forecasts(values["forecasts"])
    ]
    results.sort(key=lambda r: (
        r["period_end_date"] is None, r["period_end_date"] or date.min))
    return results


def _common_reasons(candidate, values, disclosure_date, today):
    """開示全体にかかる検証（銘柄コード・開示日）の不適合理由。"""
    reasons = []
    if (values["company_code"]
            and values["company_code"].upper()
            != str(candidate["code"]).upper()):
        reasons.append(
            f"銘柄コードが候補と一致しません"
            f"（本文: {values['company_code']}）")
    if disclosure_date is None:
        reasons.append("開示日が特定できません")
    elif disclosure_date > today:
        reasons.append("開示日が未来の日付です")
    return reasons


def _dedupe_forecasts(forecasts):
    """同じ対象期間の重複を1件に寄せる。

    内容まで同じ重複はそのまま1件にし、値が食い違う重複は
    (先の1件, True) として検証で落とす。
    """
    deduped = {}
    for forecast in forecasts:
        period = forecast["period_end_date"]
        if period not in deduped:
            deduped[period] = (forecast, False)
        elif deduped[period][0] != forecast:
            deduped[period] = (deduped[period][0], True)
    return list(deduped.values())


def _validate_forecast(forecast, disclosure_date, common_reasons,
                       pdf_text, duplicate_conflict):
    """対象期間1件分を検証し、記録する値と状態を返す。"""
    values = dict(forecast)
    values["disclosure_date"] = disclosure_date
    values["annual_is_calculated"] = False
    reasons = list(common_reasons)
    if duplicate_conflict:
        reasons.append("同じ対象期間の配当予想が複数あり値が一致しません")

    period_end = values["period_end_date"]
    if period_end is None:
        reasons.append("対象期間（期末日）が特定できません")
    elif disclosure_date is not None and (
            period_end < disclosure_date - timedelta(days=400)
            or period_end > disclosure_date + timedelta(days=800)):
        reasons.append("対象期間が開示日とかけ離れています")

    evidence = values["evidence"]
    evidence_normalized = _normalized_text(evidence)
    if not evidence:
        reasons.append("根拠箇所がありません")
    elif evidence_normalized not in _normalized_text(pdf_text):
        reasons.append("根拠箇所が開示本文に見つかりません")

    for field in ("interim_dividend", "year_end_dividend",
                  "annual_dividend", "special_dividend"):
        amount = values[field]
        if amount is not None and amount < 0:
            reasons.append("配当額が負の値です")
            break

    reasons.extend(_validate_amounts(values, evidence))

    if (values["special_dividend"] is not None
            and values["annual_dividend"] is not None
            and values["special_dividend"] > values["annual_dividend"]):
        reasons.append("特別配当が年間配当額を超えています")

    if evidence:
        reasons.extend(_evidence_amount_reasons(values,
                                                evidence_normalized))

    if reasons:
        return _rejected("；".join(reasons), values)
    if values["is_undetermined"]:
        values["status"] = "undetermined"
        values["reason"] = (
            "「未定」開示のため配当予想として使わない（従来値を残す）")
        return values
    values["status"] = "recorded"
    values["reason"] = None
    return values


def _validate_amounts(values, evidence):
    """未定・無配・年間額の確定に関する検証。values をその場で整える。"""
    if values["is_undetermined"] and values["is_no_dividend"]:
        return ["未定と無配が同時に明記されています"]
    if values["is_undetermined"]:
        # 未定自体は不適合にしない。他の検証を通れば undetermined
        # 状態で記録し、通らなければ rejected として区別できる。
        values["annual_dividend"] = None
        if evidence and "未定" not in evidence:
            return ["根拠箇所に未定の記載がありません"]
        return []
    if values["is_no_dividend"]:
        reasons = []
        stated = [values[field] for field in (
            "interim_dividend", "year_end_dividend", "annual_dividend")
            if values[field] is not None]
        if any(amount != 0 for amount in stated):
            reasons.append("無配の明記と配当額が矛盾しています")
        else:
            values["annual_dividend"] = Decimal("0")
        if evidence and not any(
                word in evidence
                for word in ("無配", "配当を行わない", "配当を実施しない")):
            reasons.append("根拠箇所に無配の記載がありません")
        return reasons
    return _validate_annual(values)


def _evidence_amount_reasons(values, evidence_normalized):
    """根拠箇所と配当額の対応付けの検証。"""
    for field in ("interim_dividend", "year_end_dividend",
                  "special_dividend"):
        amount = values[field]
        if (amount is not None
                and not _amount_in_evidence(amount, evidence_normalized)):
            return ["根拠箇所と配当額が対応付いていません"]
    annual = values["annual_dividend"]
    if (annual is not None
            and not values["annual_is_calculated"]
            and not values["is_no_dividend"]
            and not _amount_in_evidence(annual, evidence_normalized)):
        return ["根拠箇所と年間配当額が対応付いていません"]
    return []


def _validate_annual(values):
    """年間額を確定する。期末分だけを年間額にしない。"""
    interim = values["interim_dividend"]
    year_end = values["year_end_dividend"]
    annual = values["annual_dividend"]
    if annual is not None:
        if (interim is not None and year_end is not None
                and interim + year_end != annual):
            return ["中間と期末の合計が年間配当額と一致しません"]
        return []
    if interim is not None and year_end is not None:
        values["annual_dividend"] = interim + year_end
        values["annual_is_calculated"] = True
        return []
    if year_end is not None:
        return ["期末分だけの開示のため年間額として扱わない"]
    if interim is not None:
        return ["中間分だけの開示のため年間額として扱わない"]
    return ["年間配当予想が特定できません"]


def _rejected(reason, values=None):
    result = {
        "disclosure_date": None,
        "period_end_date": None,
        "interim_dividend": None,
        "year_end_dividend": None,
        "annual_dividend": None,
        "annual_is_calculated": False,
        "special_dividend": None,
        "is_undetermined": False,
        "is_no_dividend": False,
        "evidence": "",
    }
    if values:
        result.update(values)
    result["status"] = "rejected"
    result["reason"] = reason
    return result


def _failed(reason):
    result = _rejected(reason)
    result["status"] = "failed"
    return result


def _official_pdf_problem(candidate):
    """公式IRの開示PDFと確認できない理由。問題なければ None。"""
    if not candidate.get("list_url"):
        return ("公式IR一覧URLが無い候補のため、公式IRの開示PDFと"
                "確認できませんでした")
    parsed = urlparse(candidate["pdf_url"])
    if parsed.scheme not in ("http", "https") or not parsed.hostname:
        return "公式IRの開示PDFと確認できませんでした（URLの形式）"
    if not parsed.path.lower().endswith(".pdf"):
        return "公式IRの開示PDFと確認できませんでした（PDFではない）"
    try:
        validate_fetch_not_blocked(parsed.hostname)
    except ValueError:
        return ("公式IRの開示PDFと確認できませんでした"
                "（集約サイト等の自動取得禁止ドメイン）")
    return None


def _extract(connection, pdf_text, post_chat):
    messages = [
        {"role": "system", "content": _EXTRACTION_SYSTEM},
        {"role": "user",
         "content": _EXTRACTION_REQUEST + pdf_text[:_PDF_TEXT_LIMIT]},
    ]
    body = post_chat(connection, messages, extra_params=_EXTRA_PARAMS)
    return parse_extraction_answer(_extract_answer(body))


def _evaluate(connection, candidate, today, fetch_text, post_chat,
              pdf_text, pdf_fetch_error):
    """候補を評価して (記録する値の一覧, 抽出を実行したか) を返す。"""
    if not candidate.get("pdf_url"):
        return [_failed(
            "開示PDFへの直接リンクが得られませんでした")], False
    problem = _official_pdf_problem(candidate)
    if problem:
        return [_rejected(problem)], False
    if pdf_fetch_error is not None:
        return [_failed(
            "開示PDF本文を取得できませんでした"
            f"（{pdf_fetch_error}）")], False
    if pdf_text is None:
        try:
            pdf_text = fetch_text(candidate["pdf_url"])
        except Exception as e:
            reason = strip_control_chars(str(e)) or e.__class__.__name__
            return [_failed(
                f"開示PDF本文を取得できませんでした（{reason}）")], False
    if len((pdf_text or "").strip()) < _PDF_TEXT_MIN:
        return [_failed("開示PDF本文を取得できませんでした")], False
    try:
        extracted = _extract(connection, pdf_text, post_chat)
    except Exception as e:
        logger.warning(
            "配当予想の抽出に失敗しました: %s", e.__class__.__name__)
        reason = strip_control_chars(str(e)) or e.__class__.__name__
        return [_failed(f"配当予想の抽出に失敗しました（{reason}）")], True
    return validate_extractions(
        candidate, extracted, pdf_text, today), True


_RECORD_COLUMNS = (
    "code", "disclosure_key", "headline", "list_url", "pdf_url",
    "disclosure_date", "period_end_date", "interim_dividend",
    "year_end_dividend", "annual_dividend", "annual_is_calculated",
    "special_dividend", "is_undetermined", "is_no_dividend",
    "evidence", "status", "reason", "extracted_at",
)


def _record_row(candidate, values, extracted_at):
    return {
        "code": candidate["code"],
        "disclosure_key": disclosure_key(candidate),
        "headline": strip_control_chars(candidate.get("headline")),
        "list_url": candidate.get("list_url"),
        "pdf_url": candidate.get("pdf_url"),
        "disclosure_date": (
            values["disclosure_date"] or candidate.get("disclosure_date")),
        "period_end_date": values["period_end_date"],
        "interim_dividend": values["interim_dividend"],
        "year_end_dividend": values["year_end_dividend"],
        "annual_dividend": values["annual_dividend"],
        "annual_is_calculated": values["annual_is_calculated"],
        "special_dividend": values["special_dividend"],
        "is_undetermined": values["is_undetermined"],
        "is_no_dividend": values["is_no_dividend"],
        "evidence": values["evidence"] or None,
        "status": values["status"],
        "reason": values["reason"],
        "extracted_at": extracted_at,
    }


def _upsert_record(conn, candidate, values, extracted_at,
                   existing_id=None):
    """「開示＋対象期間」で1件を記録する。

    existing_id を渡した場合は、その行（対象期間が特定できなかった
    失敗・再評価待ちの仮記録）をこの期の記録として引き継ぐ。
    """
    row = _record_row(candidate, values, extracted_at)
    if existing_id is not None:
        assignments = ", ".join(
            f"{column} = %s" for column in _RECORD_COLUMNS)
        return conn.execute(
            f"UPDATE ir_dividend_forecast_records SET {assignments},"
            " updated_at = now() WHERE id = %s RETURNING *",
            tuple(row[column] for column in _RECORD_COLUMNS)
            + (existing_id,),
        ).fetchone()
    columns = ", ".join(_RECORD_COLUMNS)
    placeholders = ", ".join(["%s"] * len(_RECORD_COLUMNS))
    updates = ", ".join(
        f"{column} = EXCLUDED.{column}"
        for column in _RECORD_COLUMNS
        if column not in ("disclosure_key", "period_end_date"))
    return conn.execute(
        f"INSERT INTO ir_dividend_forecast_records({columns})"
        f" VALUES ({placeholders})"
        " ON CONFLICT (disclosure_key, period_end_date)"
        f" DO UPDATE SET {updates}, updated_at = now() RETURNING *",
        tuple(row[column] for column in _RECORD_COLUMNS),
    ).fetchone()


def _add_discovery(conn, record_id, route, run_id, candidate_date):
    conn.execute(
        "INSERT INTO ir_dividend_forecast_discoveries"
        "(record_id, discovery_route, discovery_run_id,"
        " candidate_disclosure_date) VALUES (%s, %s, %s, %s)"
        " ON CONFLICT (record_id, discovery_route, discovery_run_id)"
        " DO NOTHING",
        (record_id, route, run_id, candidate_date),
    )


def _existing_records(conn, key):
    return conn.execute(
        "SELECT * FROM ir_dividend_forecast_records"
        " WHERE disclosure_key = %s"
        " ORDER BY period_end_date NULLS LAST, id", (key,)).fetchall()


def _existing_discoveries(conn, records):
    """既存記録に付いた発見来歴を、開示単位で重複なく集める。"""
    if not records:
        return []
    rows = conn.execute(
        "SELECT DISTINCT discovery_route, discovery_run_id,"
        " candidate_disclosure_date"
        " FROM ir_dividend_forecast_discoveries"
        " WHERE record_id = ANY(%s)"
        " ORDER BY discovery_route, discovery_run_id NULLS FIRST,"
        " candidate_disclosure_date NULLS FIRST",
        ([record["id"] for record in records],)).fetchall()
    return [(row["discovery_route"], row["discovery_run_id"],
             row["candidate_disclosure_date"]) for row in rows]


def _is_retryable_rejected(record, candidate):
    """一覧URLが無い候補で落とした記録は、開示自体の問題ではない
    ため、一覧URLを持つ候補が来たら再評価する。"""
    return (record["status"] == "rejected"
            and not record["list_url"] and candidate.get("list_url"))


def process_candidate(connection, candidate, *, today, fetch_text,
                      post_chat, pdf_text=None, pdf_fetch_error=None):
    """候補1件を取得・抽出・検証して期ごとに記録し、記録行の一覧を返す。

    取得・抽出・検証の失敗は例外にせず、理由付きの記録として残す。
    pdf_text／pdf_fetch_error は、呼び出し側が同じPDFを既に取得
    済みの場合に再取得を避けるための共有口。
    """
    key = disclosure_key(candidate)
    with db() as conn:
        existing = _existing_records(conn, key)
        discoveries = _existing_discoveries(conn, existing)
        terminal = [
            record for record in existing
            if record["status"] in _TERMINAL_STATUSES
            and not _is_retryable_rejected(record, candidate)]
        if terminal:
            # 並行した経路で失敗・再評価待ちの仮記録（対象期間なし）
            # と確定記録が並んだ場合は、仮記録を残さず来歴を確定
            # 記録へ移す。
            redundant = [
                record for record in existing
                if record not in terminal
                and record["period_end_date"] is None]
            for record in redundant:
                conn.execute(
                    "DELETE FROM ir_dividend_forecast_records"
                    " WHERE id = %s", (record["id"],))
            kept = [record for record in existing
                    if record not in redundant]
            all_discoveries = discoveries + [(
                candidate["discovery_route"],
                candidate.get("discovery_run_id"),
                candidate.get("disclosure_date"))]
            for record in kept:
                for route, run_id, candidate_date in all_discoveries:
                    _add_discovery(conn, record["id"], route, run_id,
                                   candidate_date)
            conn.commit()
            return [dict(record) for record in kept]

    values_list, extracted = _evaluate(
        connection, candidate, today, fetch_text, post_chat,
        pdf_text, pdf_fetch_error)
    extracted_at = datetime.now(timezone.utc) if extracted else None
    records = _store_records(
        candidate, values_list, extracted_at, existing, discoveries)
    for record in records:
        emit_event(
            "ir_dividend_forecast.processed", code=candidate["code"],
            record_id=record["id"], status=record["status"],
            discovery_route=candidate["discovery_route"])
    return records


def _store_records(candidate, values_list, extracted_at, existing,
                   discoveries):
    """評価結果を期ごとに保存し、発見来歴を各記録へ付ける。"""
    placeholder = next(
        (record for record in existing
         if record["period_end_date"] is None), None)
    existing_periods = {
        record["period_end_date"] for record in existing}
    with db() as conn:
        records = []
        for values in values_list:
            reuse_id = None
            if (placeholder is not None
                    and values["period_end_date"] is not None
                    and values["period_end_date"] not in existing_periods):
                # 対象期間が特定できなかった仮記録を、最初の期の
                # 記録として引き継ぐ（来歴もそのまま残る）。
                reuse_id = placeholder["id"]
                placeholder = None
            records.append(_upsert_record(
                conn, candidate, values, extracted_at,
                existing_id=reuse_id))
        if placeholder is not None and all(
                record["id"] != placeholder["id"] for record in records):
            # どの期にも引き継がれなかった仮記録は残さない。来歴は
            # discoveries に集めてあるため、下で各記録へ付け直す。
            conn.execute(
                "DELETE FROM ir_dividend_forecast_records WHERE id = %s",
                (placeholder["id"],))
        all_discoveries = discoveries + [(
            candidate["discovery_route"],
            candidate.get("discovery_run_id"),
            candidate.get("disclosure_date"))]
        for record in records:
            for route, run_id, candidate_date in all_discoveries:
                _add_discovery(conn, record["id"], route, run_id,
                               candidate_date)
        conn.commit()
    return [dict(record) for record in records]
