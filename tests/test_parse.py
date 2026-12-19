"""登録系テスト用フェイクページ（#502）。

銘柄ごとのYahoo取得と日経平均取得は廃止したため、パース対象は
無い。JP_PAGE は conftest の銘柄解決差し替えが読むフェイク
ページとして残す。INDEX_PAGE は取得系テストのフェイク応答。
"""

JP_PAGE = """
<html><body>
<div class="_PriceBoard__main_x">
  <span class="_StyledNumber__value_1">1,000</span>
</div>
<dl>
  <dt class="_DataListItem__term_a"><span class="_DataListItem__name_b">前日終値</span></dt>
  <dd class="_DataListItem__dd_c"><span class="_StyledNumber__value_2">990</span></dd>
  <dt class="_DataListItem__term_a"><span class="_DataListItem__name_b">始値</span></dt>
  <dd><span class="_StyledNumber__value_2">995</span></dd>
  <dt class="_DataListItem__term_a"><span class="_DataListItem__name_b">高値</span></dt>
  <dd><span class="_StyledNumber__value_2">1,010</span></dd>
  <dt class="_DataListItem__term_a"><span class="_DataListItem__name_b">安値</span></dt>
  <dd><span class="_StyledNumber__value_2">985</span></dd>
  <dt class="_DataListItem__term_a"><span class="_DataListItem__name_b">出来高</span></dt>
  <dd><span class="_StyledNumber__value_2">123,456</span></dd>
  <dt class="_DataListItem__term_a"><span class="_DataListItem__name_b">時価総額</span></dt>
  <dd><span class="_StyledNumber__value_2">1,234,567</span></dd>
  <dt class="_DataListItem__term_a"><span class="_DataListItem__name_b">1株配当（会社予想）</span></dt>
  <dd><span class="_StyledNumber__value_2">50</span></dd>
  <dt class="_DataListItem__term_a"><span class="_DataListItem__name_b">配当利回り（会社予想）</span></dt>
  <dd><span class="_StyledNumber__value_2">5.00</span></dd>
  <dt class="_DataListItem__term_a"><span class="_DataListItem__name_b">PER（会社予想）</span></dt>
  <dd>（連）11.17 倍</dd>
  <dt class="_DataListItem__term_a"><span class="_DataListItem__name_b">PBR（実績）</span></dt>
  <dd><span class="_StyledNumber__value_2">1.23</span></dd>
</dl>
</body></html>
"""


INDEX_PAGE = """
<html><body>
<div class="_PriceBoard__main_x">
  <span class="_StyledNumber__value_1">2,000</span>
</div>
<div class="_CommonPriceBoard__price_y">
  <span class="_StyledNumber__value_9">58,644.63</span>
</div>
<dl>
  <dt class="_DataListItem__term_a"><span class="_DataListItem__name_b">前日終値</span></dt>
  <dd><span class="_StyledNumber__value_2">57,011.62</span></dd>
</dl>
</body></html>
"""


JP_PAGE_NO_TRADE = """
<html><body>
<div class="_PriceBoardMenu__menu_a">メニュー</div>
<div class="_CommonPriceBoard__price_b">
  <span class="_CommonPriceBoard__priceValue_c">---</span>
</div>
<dl>
  <dt class="_DataListItem__term_a"><span class="_DataListItem__name_b">前日終値</span></dt>
  <dd class="_DataListItem__dd_c"><span class="_StyledNumber__value_2">3,029</span></dd>
  <dt class="_DataListItem__term_a"><span class="_DataListItem__name_b">始値</span></dt>
  <dd>---</dd>
  <dt class="_DataListItem__term_a"><span class="_DataListItem__name_b">高値</span></dt>
  <dd>---</dd>
  <dt class="_DataListItem__term_a"><span class="_DataListItem__name_b">安値</span></dt>
  <dd>---</dd>
  <dt class="_DataListItem__term_a"><span class="_DataListItem__name_b">出来高</span></dt>
  <dd>---</dd>
</dl>
</body></html>
"""

