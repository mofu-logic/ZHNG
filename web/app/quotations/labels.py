"""相場表由来マスタの市場表示と市場間優先（Issue #502・#587）。

市場表示「市場（区分）」の組み立てと、重複上場銘柄でどの市場の
行を正とするかの優先（東証＞名証＞福証＞札証、parse_common.MARKETS
の順）をここに一元化する。取り込み時反映（quotations.store）・
夜間反映（jquants_apply）・新規登録の解決（stock_resolve）が
共用する。config（DATABASE_URL 必須）に依存しない。
"""
from app.quotations.parse_common import MARKETS

QUOTATION_MARKET_PRIORITY = {
    market: index for index, market in enumerate(MARKETS)}


def quotation_market_label(market, segment):
    """stocks.market に保持する市場表示。区分が空なら市場名のみ。

    区分の前後空白はここで除去し、空文字・空白のみの区分は
    区分が無いものとして市場名のみにする（取り込み時反映・
    夜間反映・新規登録の解決で前処理を揃える）。
    """
    segment = (segment or "").strip()
    if segment:
        return f"{market}（{segment}）"
    return market
