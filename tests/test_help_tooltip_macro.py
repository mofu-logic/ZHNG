"""ヘルプツールチップ（「？」）の Jinja マクロ化の仕様テスト。

仕様（合意済み）:
- 現行は各テンプレートが
  ``<span class="help" tabindex="0" data-tip="...">?</span>``
  （右寄せバリアントは ``class="help tip-right"``）を直書きし、
  見た目と挙動は共通 CSS（app.css の .help／.tip-right）で担保する。
- ヘルプ用マクロを既存の ``web/app/templates/_macros.html`` に定義し、
  全呼び出し箇所（全12箇所）をマクロ呼び出しへ置き換える。
  tip-right バリアントはマクロの引数で扱う。
- 描画結果（HTML・クラス・属性・表示）と文言（data-tip の中身）は
  現行と同一に保つ。複数行の data-tip（data.html／orders.html）も含む。
  #707 で共有 popover への aria-describedby が付いた（表示の移行は
  test_help_tooltip_popover_707.py が固定する）。

マクロ名は既存マクロ（code_link／memo_tip／benefit_cell）の流儀で
_macros.html 内から「.help の span を描くマクロ」として特定する
（名前そのものは実装の裁量に委ね、描画結果で仕様を定義する）。
"""
import re
from pathlib import Path

import pytest

from conftest import seed_settings, seed_stock_holding

TEMPLATES = (
    Path(__file__).resolve().parent.parent
    / "web" / "app" / "templates"
)

# 現行の直書き箇所の棚卸し（ファイル別件数）。
# うち data.html と orders.html は data-tip が複数行。
EXPECTED_CALLS = {
    "_investment_trusts_section.html": 1,  # tip-right（#838）
    "asset_trend_graph.html": 7,  # 属性行のヒント（#893、#1008で上昇率2件追加）
    "benefit_memos.html": 1,    # tip-right
    "component_catalog.html": 5,
    "summary.html": 1,  # KPIカードのループ内（#780、表示先は #1021）
    "data.html": 1,             # tip-right、複数行 data-tip
    "orders.html": 1,           # 複数行 data-tip
}

SUMMARY_KPI_TIPS = [
    "保有している全銘柄について「現在値 × 保有株数」を合計した、"
    "今の時価での評価額です。",
    "投資信託の表の評価額（保有口数 × 基準価額（1万口あたり）"
    "÷ 10,000）の合計です。\n基準価額は手入力かCSV取り込みで"
    "更新します。",
    "保有株の損益額（現在値が取得できている銘柄）と投資信託の"
    "損益額の合計です。\n投資信託の損益額は、評価額 − 保有口数×"
    "平均取得額÷10,000です。\n現在値が取得できていない保有株は"
    "含まれません。",
    "保有株の損益額の合計です。\n計算：保有株 評価額合計 − "
    "保有株 取得額合計。\n現在値が取得できていない保有株は"
    "含まれません。\n投資信託は含みません。",
    "保有株の損益額を、保有株の取得額合計で割った割合です。\n"
    "計算：保有株 損益額 ÷ 保有株 取得額合計。\n現在値が取得"
    "できていない保有株は、損益額と取得額のどちらにも含め"
    "ません。\n投資信託は含みません。",
    "投資信託の損益額の合計です。\n計算：投資信託 評価額合計 − "
    "投資信託 取得額合計。\n取得額は、保有口数×平均取得額"
    "÷10,000をファンドごとに四捨五入した合計です。\n保有株は"
    "含みません。",
    "投資信託の損益額を、投資信託の取得額合計で割った割合"
    "です。\n計算：投資信託 損益額 ÷ 投資信託 取得額合計。\n"
    "取得額は、保有口数×平均取得額÷10,000をファンドごとに"
    "四捨五入した合計です。\n保有株は含みません。",
    "各銘柄の「1株配当（会社予想）× 保有株数」を合計した、"
    "1年分の配当の見込み額です。\n"
    "税金は引かれていない金額です。\n"
    "1株配当は会社予想です。\n直近の修正開示がまだ反映されて"
    "いない場合は、開示日が古いままになります。",
    "年間配当（税引き前）から税金を引いて、12か月で割った"
    "金額です。\n計算：年間配当 ×（1 − 税率）÷ 12。\n"
    "投資信託の分配金は含みません。\n税率は設定のKPI節で変更"
    "できます。",
    "投資信託の表の分配金（毎月分配される額）の合計 × 12 です。\n"
    "受取・再投資のどちらも含みます。\n分配金の増減は見込んで"
    "いません。",
    "投資信託の表の分配金（毎月分配される額）の合計です。\n"
    "受取・再投資のどちらも含みます。\n分配金の増減は見込んで"
    "いません。",
    "年間配当（税引き後）と年間分配金を合わせた、1年分の"
    "収入の見込みです。\n配当は税引き後で足しています。\n"
    "分配金は受取・再投資のどちらも含みます。\n計算：年間配当"
    "（税引き後）＋年間分配金。",
    "月あたり配当（税引き後）と月あたり分配金を合わせた、1か月"
    "あたりの収入の見込みです。\n配当は税引き後で足しています。\n"
    "分配金は受取・再投資のどちらも含みます。\n計算：月あたり配当"
    "（税引き後）＋月あたり分配金。",
    "「年間配当 ÷ 保有株 評価額合計」で求めた、保有株全体と"
    "しての利回りです。\n投資信託は含みません。\n"
    "保有額が大きいほど効きます（加重平均）。",
    "銘柄ごとに「1株配当 ÷ 現在値」で求めた利回りを、単純に平均した"
    "ものです。\n保有額の大きい・小さいは考慮しません。\n"
    "今買うとした場合の利回りの目安です。",
    "銘柄ごとに「1株配当 ÷ 平均取得単価」で求めた利回りを、単純に"
    "平均したものです。\n自分が買った金額に対して、配当がどれだけ"
    "戻ってくるかを見る指標です。",
]

TRUST_TIP = (
    "非上場の一般投資信託です。\n"
    "基準価額は自動取得せず、手入力かCSV取り込みで更新します。\n"
    "基準価額と平均取得額は1万口あたりの金額、"
    "分配金は毎月分配される額です。"
)
CANDIDATES_TIP = (
    "リサーチ中の銘柄です。銘柄コード（完全一致）を入力すると、"
    "登録済み銘柄・銘柄マスタ・株式相場表由来の"
    "情報（名証・福証・札証のみの銘柄や上場直後の銘柄も含みます）と"
    "株式相場表の最新終値で登録します。マスタに無い銘柄は相場表由来の"
    "情報だけで登録され、配当予想や指標は空欄になります。登録した銘柄は夜間バッチの"
    "反映対象にも"
    "追加され、情報が更新されます。\n"
    "1株配当は会社予想です。直近の修正開示がまだ反映されていない場合は、開示日が古いままになります。PBR・自己資本比率・ROEは直近年度と最新終値から計算した値で、計算に使う値がない項目は空欄になります。"
)
BENEFIT_MEMOS_TIP = (
    "株主優待の型・申込書や優待品の届いた日・申込期限・申込状態を"
    "管理します。\n"
    "表示されるのは、優待の状態が「あり」または「廃止」で、"
    "現在保有している銘柄だけです。"
)
CATALOG_TIP = (
    "これはツールチップの見本です。\n説明文は data-tip に入れ、"
    "共有の popover で表示します。"
)
ORDERS_TIP = (
    "分割・併合：株式の分割や併合があったとき\n"
    "移管：別の証券会社や口座へ、取得単価を引き継いで移すとき\n"
    "単価付け替え：NISA口座から課税口座へ払い出すときなど、"
    "移した先で取得単価を時価に付け替えるとき\n"
    "銘柄変更：銘柄コードの変更があったとき\n"
    "その他の取得：相続や贈与など、購入以外の方法で手に入れたとき"
)
DATA_TIP_LINES = [
    "AIでの優待情報取得・保有株のニュース取得と、各種データの取得・反映・取り込み結果の確認を行う画面です。",
    "AIでの優待情報取得は、優待情報に空欄がある銘柄について公式ページから優待情報を探し、空欄だけを埋めます。",
    "入力済みの内容は上書きせず、公式ページの内容と食い違う場合は結果表に「要確認」と出します。",
    "確認できなかった銘柄は空欄のまま残り、次回実行で再び対象になります。",
    "優待体感額は埋めません。",
    "表は「毎日の取得・反映」「株式相場表」「常時処理」に分かれ、項目ごとに状態・最新データ・最終成功・件数・内容・次回予定を示します。",
    "状態は、正常／失敗（赤字。未取得の内容と最終成功を表示）／取得中・処理待ち／記録なし／確認できません。",
    "予定を過ぎても新しい成功が無い場合も失敗として表示します。",
    '毎日の取得・反映は毎日" ~ nightly_batch_start_time ~ "（JST固定）、名証・福証・札証の相場表は次の取引日9:00以降に自動取得し、東証は手動ダウンロード待ちです。',
    "財務系列の抽出は常時処理、祝日カレンダーは年1回更新します。",
    "国債金利情報はファイル保存キャッシュを表示し、この画面の表示では取得しません。",
    "キャッシュが無ければ記録なしで、AI相談時に取得して保存されます。",
    "次回予定は次の営業日9:30頃です。",
    "配当予想や指標は、データがまだ取り込まれていない場合は空欄か、直近に取り込めた値のままになります。",
    "開示日で鮮度を確認できます。",
    "株価は各取引所の相場表の取り込みが正です。",
]


def _template(name):
    return (TEMPLATES / name).read_text(encoding="utf-8")


def _macros():
    """_macros.html のマクロを (名前, 引数名リスト, 本体) で返す。"""
    text = _template("_macros.html")
    found = re.findall(
        r"\{%\s*macro\s+(\w+)\s*\((.*?)\)\s*%\}(.*?)"
        r"\{%\s*endmacro\s*%\}",
        text, re.S,
    )
    return [
        (
            name,
            [p.split("=")[0].strip() for p in params.split(",")
             if p.strip()],
            body,
        )
        for name, params, body in found
    ]


def _help_macro():
    """`.help` の span を描くマクロを (名前, 引数名リスト, 本体) で返す。"""
    for name, params, body in _macros():
        if 'class="help' in body:
            return name, params, body
    return None


def _require_help_macro():
    macro = _help_macro()
    assert macro is not None, (
        "_macros.html にヘルプツールチップ用マクロ"
        "（class=\"help\" の span を描くマクロ）が定義されていません"
    )
    return macro


def _render_help(tip, tip_right=False):
    """ヘルプ用マクロを描画する。

    tip-right の指定方法（第2引数の名前や型）は実装の裁量に委ね、
    よくある形（真偽値／"right" 文字列、キーワード／位置）を試して
    tip-right 付きで描画できる形を採用する。
    """
    name, params, _body = _require_help_macro()
    from app.templating import templates

    env = templates.env

    def render(call):
        tmpl = env.from_string(
            '{% from "_macros.html" import ' + name + " %}{{ " + call + " }}"
        )
        return tmpl.render(tip=tip).strip()

    if not tip_right:
        return render(f"{name}(tip)")
    attempts = []
    if len(params) >= 2:
        attempts.append(f"{name}(tip, {params[1]}=True)")
        attempts.append(f'{name}(tip, {params[1]}="right")')
    attempts.append(f"{name}(tip, True)")
    attempts.append(f'{name}(tip, "right")')
    for call in attempts:
        try:
            out = render(call)
        except Exception:
            continue
        if "tip-right" in out:
            return out
    raise AssertionError(
        "ヘルプ用マクロを tip-right バリアントで描画できません"
        f"（試した呼び出し: {attempts}）"
    )


def _help_spans(page):
    """描画済みページから (class, data-tip) の一覧を順序どおり返す。"""
    return re.findall(
        r'<span class="(help[^"]*)" tabindex="0" '
        r'data-tip="(.*?)"[^>]*>\?</span>',
        page, re.S,
    )


# ------------------------------------------------------- マクロ定義


def test_macros_file_defines_help_macro():
    name, params, body = _require_help_macro()
    assert params, "ヘルプ用マクロには data-tip の文言の引数が必要です"
    assert 'tabindex="0"' in body, body
    assert "data-tip" in body, body
    assert ">?</span>" in body.replace(" ", ""), body


def test_help_macro_renders_normal_span_exactly():
    tip = "通常のツールチップ文言です。"
    out = _render_help(tip)
    assert out == (
        f'<span class="help" tabindex="0" data-tip="{tip}" '
        f'aria-describedby="tooltip-popover">?</span>'
    ), out


def test_help_macro_renders_tip_right_span_exactly():
    tip = "右寄せのツールチップ文言です。"
    out = _render_help(tip, tip_right=True)
    assert out == (
        f'<span class="help tip-right" tabindex="0" '
        f'data-tip="{tip}" aria-describedby="tooltip-popover">?</span>'
    ), out


def test_help_macro_renders_multiline_tip_verbatim():
    out = _render_help(ORDERS_TIP)
    assert out == (
        f'<span class="help" tabindex="0" data-tip="{ORDERS_TIP}" '
        f'aria-describedby="tooltip-popover">?</span>'
    ), out


# ------------------------------------------------- 呼び出し箇所の置換


def test_no_template_writes_help_span_directly():
    offenders = []
    for path in sorted(TEMPLATES.glob("*.html")):
        if path.name == "_macros.html":
            continue  # マクロ定義側にだけ直書きが残る
        if 'class="help' in path.read_text(encoding="utf-8"):
            offenders.append(path.name)
    assert not offenders, (
        f"ヘルプ span を直書きしているテンプレートが残っています: "
        f"{offenders}"
    )


@pytest.mark.parametrize(
    "filename,count", sorted(EXPECTED_CALLS.items())
)
def test_template_calls_help_macro(filename, count):
    name, _params, _body = _require_help_macro()
    text = _template(filename)
    calls = re.findall(r"\b" + re.escape(name) + r"\s*\(", text)
    assert len(calls) == count, (
        f"{filename} のヘルプマクロ呼び出しは {count} 件のはずが "
        f"{len(calls)} 件です"
    )
    imports = re.findall(
        r'\{%\s*from\s+"_macros\.html"\s+import\s+([^%]+)%\}', text
    )
    assert any(
        re.search(r"\b" + re.escape(name) + r"\b", group)
        for group in imports
    ), f"{filename} が _macros.html から {name} を import していません"


def test_multiline_tip_text_preserved_in_orders_template():
    text = _template("orders.html")
    for line in ORDERS_TIP.split("\n"):
        assert line in text, f"orders.html から文言が欠けています: {line}"


def test_multiline_tip_text_preserved_in_data_template():
    text = _template("data.html")
    for line in DATA_TIP_LINES:
        assert line in text, f"data.html から文言が欠けています: {line}"
    # #646: 開始時刻は唯一の正 NIGHTLY_BATCH_START_TIME を
    # ハンドラから渡してヘルプ文言へ差し込み、リテラルを持たない。


# ------------------------------------------------- 画面描画（回帰担保）


def test_summary_renders_kpi_help_tips(client, db):
    seed_settings(db)
    spans = _help_spans(client.get("/summary").text)
    # KPIカードの「？」が最上段に並ぶ（#1021）。
    assert spans[:len(SUMMARY_KPI_TIPS)] == [
        ("help", tip) for tip in SUMMARY_KPI_TIPS
    ], spans


def test_dashboard_renders_trust_help_tip(client, db):
    seed_settings(db)
    spans = _help_spans(client.get("/").text)
    # 銘柄一覧に残るのは投資信託の見出しの「？」（#838、#1021）。
    assert spans == [("help tip-right", TRUST_TIP)], spans


def test_candidates_has_no_pagehead_help(client, db):
    # 「銘柄一覧 ?」は外した（#1021）。
    seed_settings(db)
    spans = _help_spans(client.get("/candidates").text)
    assert ("help tip-right tip-wide", CANDIDATES_TIP) not in spans, spans


def test_benefit_memos_renders_tip_right_help(client, db):
    seed_settings(db)
    spans = _help_spans(client.get("/benefit-memos").text)
    assert ("help tip-right", BENEFIT_MEMOS_TIP) in spans, spans


def test_data_renders_multiline_tip_right_help(client, db):
    seed_settings(db)
    seed_stock_holding(db)
    spans = _help_spans(client.get("/data").text)
    tip_right = [tip for cls, tip in spans if cls == "help tip-right tip-wide"]
    assert len(tip_right) == 1, spans
    expected = (
        "AIでの優待情報取得・保有株のニュース取得と、各種データの取得・反映・取り込み結果の確認を行う画面です。" "\n"
        "AIでの優待情報取得は、優待情報に空欄がある銘柄について公式ページから優待情報を探し、空欄だけを埋めます。" "\n"
        "入力済みの内容は上書きせず、公式ページの内容と食い違う場合は結果表に「要確認」と出します。" "\n"
        "確認できなかった銘柄は空欄のまま残り、次回実行で再び対象になります。" "\n"
        "優待体感額は埋めません。" "\n"
        "表は「毎日の取得・反映」「株式相場表」「常時処理」に分かれ、項目ごとに状態・最新データ・最終成功・件数・内容・次回予定を示します。" "\n"
        "状態は、正常／失敗（赤字。未取得の内容と最終成功を表示）／取得中・処理待ち／記録なし／確認できません。" "\n"
        "予定を過ぎても新しい成功が無い場合も失敗として表示します。" "\n"
        "毎日の取得・反映は毎日01:00（JST固定）、名証・福証・札証の相場表は次の取引日9:00以降に自動取得し、東証は手動ダウンロード待ちです。" "\n"
        "財務系列の抽出は常時処理、祝日カレンダーは年1回更新します。" "\n"
        "国債金利情報はファイル保存キャッシュを表示し、この画面の表示では取得しません。" "\n"
        "キャッシュが無ければ記録なしで、AI相談時に取得して保存されます。" "\n"
        "次回予定は次の営業日9:30頃です。" "\n"
        "配当予想や指標は、データがまだ取り込まれていない場合は空欄か、直近に取り込めた値のままになります。" "\n"
        "開示日で鮮度を確認できます。" "\n"
        "株価は各取引所の相場表の取り込みが正です。"
    )
    assert tip_right[0] == expected, tip_right[0]


def test_orders_renders_multiline_help(client, db):
    seed_settings(db)
    spans = _help_spans(client.get("/orders-and-stock-events").text)
    assert ("help", ORDERS_TIP) in spans, spans


def test_component_catalog_renders_help_sample(client, db):
    seed_settings(db)
    spans = _help_spans(client.get("/component-catalog").text)
    assert ("help", CATALOG_TIP) in spans, spans
