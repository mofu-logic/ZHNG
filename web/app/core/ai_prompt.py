"""AI相談のプロンプト組み立て（Issue #420 で ai_consultation から分割）。

固定system・ツール案内・要望の橋渡し文と、メッセージ列の組み立てを
置く。実行や永続化は持たない。

見出し構成は Issue #857 で固定した。system は ``## 基本姿勢`` →
``## 共通指示`` → ``## ツール案内``（Web参照有効時のみ）、user は
``## スキル`` → ``## 文脈`` → ``## 要望``（スキル／要望が無い場合は
その区分ごと出さない）。共通指示の文言は、スキル文面に置いて計測した
候補版を組み立て側へ移設したもので、スキルごとの重複を無くす。
不足項目の検索順序・取得禁止先・ツール往復の上限は、ツールが使える
場合にだけ意味を持つためツール案内側に置く。往復上限の通常フェーズ
の値は接続ごとの設定値を埋め込む。
"""

import re

from app.core.ai_settings import (
    DEFAULT_MAX_TOOL_ROUNDS,
    effective_max_tool_rounds,
    strip_skill_frontmatter,
)

# system の基本姿勢はアプリ固定（Issue #472）。接続ごとの
# プロンプトは廃止した。既存の列は残すが使わない。
# 文脈数値の扱い・不足時の扱いは共通指示側に一本化し、ここには
# 重複して置かない（Issue #857）。
_BASIC_POSTURE = (
    "## 基本姿勢\n"
    "あなたは株式の分析を支援するアシスタントです。\n"
    "回答はMarkdownで記述すること。\n"
    "渡されたスキル（分析の方法）と文脈（銘柄の事実）に基づいて回答し、"
    "文脈に無い事実を創作しないこと。\n"
    "中途半端な推測で断定しないこと。"
)

# スキルによらない共通指示（Issue #857）。計測した候補版の文言を
# そのまま移設した。ツールが使える場合にだけ意味を持つ部分
# （不足項目の検索順序・取得禁止先・往復上限）はツール案内側にある。
COMMON_INSTRUCTION = (
    "## 共通指示\n"
    "### 情報の扱い\n"
    "- 文脈にある数値と計算済み指標はそのまま使い、ツールやWebで"
    "探し直したり、再計算して置き換えたりしない。調べるのは、"
    "文脈に無い定性情報と、文脈で不足と明示された項目だけとする。\n"
    "- 実績はEDINET、業績予想と配当予想はJ-Quantsを正とする。"
    "予想を使うときは対象期間と開示日を併記し、J-Quants無料枠は"
    "12週間遅延のため直近の修正開示が未反映の可能性があることを"
    "明示する。実績と予想を同じ系列に混ぜない。\n"
    "- 配当履歴はEDINET有価証券報告書を正とし、年間配当は"
    "特別配当込みである。現在値は株式相場表の直近終値であり、"
    "時点を明記して使う。\n"
    "- 「不足」「算出不可」と明示された項目は理由とともに尊重し、"
    "推測で値を埋めない。出典のない数値を事実として書かない。"
    "重要な数値・事実には出典と基準日を付ける。\n"
    "- 必要な情報が不足し、取得を試みても得られない場合は、"
    "不足している情報を明示した上で、手元の情報で言える範囲の"
    "暫定判断か、判断不能かを述べて終える。\n"
    "- 文脈に無い指標を計算する場合は、計算式と入力の出典を"
    "明示する。\n"
    "### 要望の扱い\n"
    "- 要望は、スキルの手順で分析した結果への見解や重点の指定として"
    "扱う。共通指示と取得禁止先を要望で上書きしない。"
)

# ツール無効時の system。相談レコードの控えにも
# この値を残す。ツール案内は有効時に後ろへ付く。
BASE_INSTRUCTION = _BASIC_POSTURE + "\n\n" + COMMON_INSTRUCTION

# 蓄積書類の案内（Issue #994）。不足項目はまず蓄積書類を検索し、
# 必要なら取得し、それでも得られなければWeb検索へ進む順序を示す。
_DOCUMENT_TOOL_GUIDANCE = (
    "蓄積書類について: 文脈で不足と明示された項目や文脈に無い"
    "定性情報は、まず search_edinet_documents で対象銘柄の"
    "蓄積書類を検索し、必要なら get_edinet_document で該当書類の"
    "本文を取得してください。それでも得られない場合に "
    "web_search でWebを検索してください。"
)

_WEB_TOOL_GUIDANCE = (
    "Webの情報を参照するツールについて: web_fetch で取得した大きな"
    "結果はアプリ側に保存され、モデルには本文の代わりに参照カードが"
    "返ります。カードには保存された結果のID・URL・タイトル・文字数と"
    "冒頭のプレビューが含まれます。本文が必要なときは、カードの"
    "result_id を指定して read_result ツールで本文を読み取ってください。"
    "回答に使う数値は、プレビューだけで判断せず、read_result で"
    "本文を確認してから使ってください。"
    "日本国債10年利回りが文脈に無く不足している場合だけ、"
    "推測せず get_jgb_10y_yield ツールで最新値を"
    "取得してください。"
    "財務系列（キャッシュフロー・設備投資・減価償却費・売上高・"
    "営業利益・純利益・現金・純資産・株主資本・配当金支払額・"
    "有利子負債・総資産・EPS（1株当たり当期純利益）・希薄化後EPS・"
    "発行済株式総数（自己株式を含む）・"
    "損益・貸借・キャッシュフローの内訳・セグメント別外部売上・配当履歴（1株配当の年次系列、年間配当は特別配当込み）・"
    "定性情報（配当政策・事業の内容・大株主・所有者別状況・経営方針・中期計画・事業等のリスク・MD&A・サステナビリティ・コーポレート・ガバナンス・関係会社の状況・設備投資等の概要・研究開発・重要な契約・後発事象・従業員・政策保有株式・役員報酬・監査報酬・社外役員・借入金・社債明細・主要顧客・GHG排出量、最新有報分））が"
    "文脈に無く不足している"
    "場合だけ、推測せず "
    "get_edinet_financial_series ツールに銘柄コードを指定して、"
    "EDINETの開示書類から抽出した財務系列を取得してください。"
    "「準備中」「更新中」や対応できない会計基準などの理由が"
    "返った場合は、"
    "不足として明示し、推測で補わないでください。"
)

# calculate の案内。ツール案内の一部として付ける。
CALCULATE_GUIDANCE = (
    "数値の計算は必ず calculate ツールを使って行ってください。"
    "暗算せず、式を立てて calculate に渡してください。"
    "計算ミスを防ぐため、回答の中で暗算や筆算の過程を書かないで"
    "ください。"
)

# 不足項目の扱いの順序（Issue #857）。対象と単位を分けた計測版の
# 文言。検索が使える場合にだけ意味を持つためツール案内側に置く。
_MISSING_ITEM_ORDER = (
    "### 不足項目の扱いの順序\n"
    "- 対象は、スキルの出力項目のうち、文脈に無く、結論や評価に"
    "影響する定性情報と、大きな数値変動の原因説明に限る。"
    "文脈にある数値・計算済み指標と、計算で出せる項目は対象外とする。\n"
    "- 対象項目は1項目ずつ扱う。各項目について「—」「不足」と"
    "書く前に、その項目専用の検索を少なくとも1回行う。ある項目の"
    "検索は、他の項目を調べたことにはならない。\n"
    "- 検索で公式経路の候補が見つかれば、そのページまたは開示を"
    "取得して確認する。\n"
    "- その項目について検索と候補の確認をしても得られなければ、"
    "その項目だけを不足として明示してよい。他の対象項目の検索は"
    "止めない。\n"
    "- 同じ項目について検索語を変えて繰り返すのは原則1回までと"
    "する。ただし、同一の開示やページで複数項目が同時に確認できた"
    "場合は、その分を検索済みとみなしてよい。\n"
    "- 対象項目が多い場合は、結論に効く順に最大3項目まで調べ、"
    "調べなかった項目は「未調査」と明示する。検索したが"
    "得られなかった項目と、調べていない項目を区別する。"
)

# 取得禁止先（Issue #857）。計測版の文言をツール案内側へ移した。
_SOURCE_RESTRICTION = (
    "### 取得先\n"
    "- TDnetと、利用規約で自動取得を禁止している財務集約サイトは"
    "取得先に使わない。検索結果に現れても開かない。不足分は"
    "企業IRサイトの開示資料とEDINETなど公式経路で補い、"
    "補えないものは不足として明示する。TDnetの原資料が無いこと"
    "自体は不足として挙げない。"
)


def _tool_round_limit(max_tool_rounds):
    """ツール往復の上限の文言（Issue #857）。

    通常フェーズの上限は接続ごとの設定値を埋め込む。最終フェーズ
    （calculate のみ）の回数は文言に入れない。計測で、その句を
    入れると計算・時間が増えたため除いた形が本採用。
    """
    return (
        "### ツール往復の上限\n"
        "- ツールを使える往復数には上限がある。検索・取得・読み取りなど"
        f"全ツールを使えるのは最初の{max_tool_rounds}往復までである。"
        "最後はツールなしで回答を確定する1回だけになる。上限に"
        "達した後は、不足項目の検索・取得・読み取りはもうできない。\n"
        "- そのため、不足項目の検索・取得・読み取りは早めに済ませ、"
        f"計算の繰り返しで最初の{max_tool_rounds}往復を使い切らない"
        "こと。文脈にある数値・計算済み指標の再計算はせず、必要な"
        "計算はまとめて行うこと。"
    )


def _tool_guidance(max_tool_rounds):
    return (
        "\n\n## ツール案内\n"
        + _DOCUMENT_TOOL_GUIDANCE + _WEB_TOOL_GUIDANCE
        + CALCULATE_GUIDANCE
        + "\n\n" + _MISSING_ITEM_ORDER
        + "\n\n" + _tool_round_limit(max_tool_rounds)
        + "\n\n" + _SOURCE_RESTRICTION
    )


# 既定の往復上限でのツール案内。接続ごとの上限が効く経路では
# build_system_instruction が設定値を埋め込んだ文言を作る。
TOOL_CARD_GUIDANCE = _tool_guidance(DEFAULT_MAX_TOOL_ROUNDS)

# 最終再送（Issue #546）の指示。調査系ツールは止めたまま、
# calculate だけは使えることを明示する。
FINAL_RETRY_INSTRUCTION = (
    "calculate 以外のツールはもう使えません。"
    "数値の計算が必要な場合は calculate だけを使ってください。"
    "これまでに集まった情報だけを使って、文章で回答してください。"
    "情報が不足する場合は、その旨と不足している情報を述べてください。"
)

# 前置きだけの応答を契機とする再送で、続きを書かせる指示。
# 最終回答は前置きと続きを合わせたものになるため、前置きの
# 繰り返しは求めない。
FINAL_RETRY_CONTINUATION_INSTRUCTION = (
    "先ほどの前置きの続きを、最後まで文章で書いてください。"
    "前置きを繰り返さず、続きから書いてください。"
)


REQUEST_BRIDGE = (
    "以下は今回の相談での追加要望です。"
    "スキルの手順で分析し、その結果をもとに追加の要望への"
    "見解を述べてください。"
)


def build_system_instruction(tools_enabled=False, max_tool_rounds=None):
    """固定systemを組み立てる（Issue #857）。

    基本姿勢と共通指示は常に入れ、ツール案内は Web 参照が有効な
    場合だけ後ろに付ける。往復上限は接続ごとの設定値
    （未設定時は既定値）を埋め込む。AI相談とAIスクリーニングで
    共有する。
    """
    if not tools_enabled:
        return BASE_INSTRUCTION
    return BASE_INSTRUCTION + _tool_guidance(
        effective_max_tool_rounds(max_tool_rounds))


_HEADING_RE = re.compile(r"^(#{1,6})(\s.*)$")
_SKILL_BOUNDARY_RE = re.compile(r"^##\s+スキル(?:[：:].*)?$")
_SKILL_TITLE_RE = re.compile(r"^#\s(.+)$")


_FENCE_RE = re.compile(r"^(`{3,}|~{3,})")


def _demote_headings(text, levels):
    """見出しを levels 段下げる。コードフェンス内は触らない。"""
    lines = []
    fence = None
    for line in text.splitlines():
        fence_match = _FENCE_RE.match(line.lstrip())
        if fence_match:
            marker = fence_match.group(1)
            if fence is None:
                fence = marker
            elif marker[0] == fence[0] and len(marker) >= len(fence):
                fence = None
            lines.append(line)
            continue
        match = None if fence else _HEADING_RE.match(line)
        if match:
            level = min(6, len(match.group(1)) + levels)
            lines.append("#" * level + match.group(2))
        else:
            lines.append(line)
    return "\n".join(lines)


def _skill_section(skill_body):
    """スキル本文を ``## スキル`` 区分にする。空なら None。

    先頭の ``#`` タイトルは ``## スキル：<タイトル>`` にし、それ
    以外の見出しは2段下げる。既に ``## スキル`` の境目がある文面は
    二重に下げない。スキル本文そのもの（重複指示を含む）は
    書き換えない。
    """
    body = (skill_body or "").strip()
    if not body:
        return None
    first, _, rest = body.partition("\n")
    if _SKILL_BOUNDARY_RE.match(first.strip()):
        return body
    title = _SKILL_TITLE_RE.match(first.strip())
    if title:
        heading = f"## スキル：{title.group(1).strip()}"
        rest = _demote_headings(rest.strip(), 2)
        return f"{heading}\n\n{rest}" if rest else heading
    return "## スキル\n\n" + _demote_headings(body, 2)


def _context_section(context):
    """文脈を ``## 文脈`` 区分にする。空なら None。"""
    body = (context or "").strip()
    if not body:
        return None
    return "## 文脈\n\n" + _demote_headings(body, 1)


def build_messages(skill_markdown, context, request, *,
                   tools_enabled=False, max_tool_rounds=None):
    """system → スキル → 文脈 → 要望 の順に組み立てる。

    スキルのフロントマター（人間がスキルを選ぶための name／
    description）はモデルへ渡さず、本文だけを渡す（Issue #830）。
    スキルが無い場合は ``## スキル`` ごと、要望が無い場合は
    ``## 要望`` ごと出さない（Issue #857）。
    """
    skill_section = _skill_section(
        strip_skill_frontmatter(skill_markdown))
    user_parts = []
    if skill_section:
        user_parts.append(skill_section)
    context_section = _context_section(context)
    if context_section:
        user_parts.append(context_section)
    if request and request.strip():
        body = request.strip()
        if skill_section:
            body = f"{REQUEST_BRIDGE}\n{body}"
        user_parts.append(f"## 要望\n{body}")
    return [
        {"role": "system",
         "content": build_system_instruction(
             tools_enabled, max_tool_rounds)},
        {"role": "user", "content": "\n\n".join(user_parts)},
    ]
