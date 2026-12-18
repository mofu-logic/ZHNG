"""日経平均ページのパースと、登録系テスト用フェイクページ（#502）。

銘柄ごとのYahoo取得は廃止したため、パース対象は残存する日経平均
だけである。JP_PAGE は conftest の銘柄解決差し替えが読むフェイク
ページとして残す。
"""
from app.main import parse_index_page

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


def test_parse_index_page_uses_common_price_board():
    # The generic board earlier in the page is a different index (TOPIX);
    # the Nikkei value must come from _CommonPriceBoard__price_.
    price, fields = parse_index_page(INDEX_PAGE)
    assert price == 58644.63
    assert fields["前日終値"] == 57011.62


def test_parse_index_page_missing():
    price, _ = parse_index_page("<html><body></body></html>")
    assert price is None


JP_PAGE_DECIMAL = """
<html><body>
<div class="_PriceBoardMenu__menu_a">メニュー</div>
<div class="_CommonPriceBoard__price_b">
  <span class="_StyledNumber__value_1">830.4</span>
</div>
<div class="_PriceChangeLabel__label_c">
  <span class="_StyledNumber__value_2">3.4</span>
</div>
<div class="_PtsPrice__price_d">
  <span class="_StyledNumber__value_2">831.9</span>
</div>
<dl>
  <dt class="_DataListItem__term_a"><span class="_DataListItem__name_b">前日終値</span></dt>
  <dd class="_DataListItem__dd_c"><span class="_StyledNumber__value_2">825.3</span></dd>
  <dt class="_DataListItem__term_a"><span class="_DataListItem__name_b">始値</span></dt>
  <dd><span class="_StyledNumber__value_2">828.0</span></dd>
  <dt class="_DataListItem__term_a"><span class="_DataListItem__name_b">高値</span></dt>
  <dd><span class="_StyledNumber__value_2">835.2</span></dd>
  <dt class="_DataListItem__term_a"><span class="_DataListItem__name_b">安値</span></dt>
  <dd><span class="_StyledNumber__value_2">826.5</span></dd>
  <dt class="_DataListItem__term_a"><span class="_DataListItem__name_b">出来高</span></dt>
  <dd><span class="_StyledNumber__value_2">1,234,500</span></dd>
  <dt class="_DataListItem__term_a"><span class="_DataListItem__name_b">時価総額</span></dt>
  <dd><span class="_StyledNumber__value_2">1,234,567</span></dd>
  <dt class="_DataListItem__term_a"><span class="_DataListItem__name_b">1株配当（会社予想）</span></dt>
  <dd><span class="_StyledNumber__value_2">50</span></dd>
  <dt class="_DataListItem__term_a"><span class="_DataListItem__name_b">配当利回り（会社予想）</span></dt>
  <dd><span class="_StyledNumber__value_2">6.02</span></dd>
  <dt class="_DataListItem__term_a"><span class="_DataListItem__name_b">PER（会社予想）</span></dt>
  <dd>（連）28.63 倍</dd>
  <dt class="_DataListItem__term_a"><span class="_DataListItem__name_b">PBR（実績）</span></dt>
  <dd><span class="_StyledNumber__value_2">1.23</span></dd>
</dl>
</body></html>
"""


INDEX_PAGE_BOARD_EXTRA_ATTR = """
<html><body>
<div class="_CommonPriceBoard__price_y" data-kind="board">
  <span class="_StyledNumber__value_9">58,644.63</span>
</div>
<dl>
  <dt class="_DataListItem__term_a"><span class="_DataListItem__name_b">前日終値</span></dt>
  <dd><span class="_StyledNumber__value_2">57,011.62</span></dd>
</dl>
</body></html>
"""


INDEX_PAGE_BOARD_CLASS_IN_MIDDLE = """
<html><body>
<div data-kind="board" class="_CommonPriceBoard__price_y" data-other="x">
  <span class="_StyledNumber__value_9">58,644.63</span>
</div>
</body></html>
"""


INDEX_PAGE_NESTED_WRAPPER = """
<html><body>
<div class="_CommonPriceBoard__price_y">
  <div class="price-wrap"><p class="inner-wrap"><span class="_StyledNumber__value_9">58,644.63</span></p></div>
</div>
</body></html>
"""


INDEX_PAGE_BOARD_NO_VALUE = """
<html><body>
<div class="_CommonPriceBoard__price_y">
  <span class="_CommonPriceBoard__priceValue_z">---</span>
</div>
<div>
  <span class="_StyledNumber__value_9">58,644.63</span>
</div>
<dl>
  <dt class="_DataListItem__term_a"><span class="_DataListItem__name_b">前日終値</span></dt>
  <dd><span class="_StyledNumber__value_2">57,011.62</span></dd>
</dl>
</body></html>
"""


INDEX_PAGE_BOARD_DASH = """
<html><body>
<div class="_CommonPriceBoard__price_y">
  <span class="_StyledNumber__value_9">---</span>
</div>
<dl>
  <dt class="_DataListItem__term_a"><span class="_DataListItem__name_b">前日終値</span></dt>
  <dd><span class="_StyledNumber__value_2">57,011.62</span></dd>
</dl>
</body></html>
"""


INDEX_PAGE_GENERIC_BOARD_ONLY = """
<html><body>
<div class="_PriceBoard__main_x">
  <span class="_StyledNumber__value_1">2,000</span>
</div>
<dl>
  <dt class="_DataListItem__term_a"><span class="_DataListItem__name_b">前日終値</span></dt>
  <dd><span class="_StyledNumber__value_2">57,011.62</span></dd>
</dl>
</body></html>
"""


def test_parse_index_page_price_board_with_extra_attribute():
    price, fields = parse_index_page(INDEX_PAGE_BOARD_EXTRA_ATTR)
    assert price == 58644.63
    assert fields["前日終値"] == 57011.62


def test_parse_index_page_price_board_class_between_attributes():
    # The class attribute with attributes on both sides is still the
    # common price board.
    price, _ = parse_index_page(INDEX_PAGE_BOARD_CLASS_IN_MIDDLE)
    assert price == 58644.63


def test_parse_index_page_styled_number_nested_in_wrapper():
    price, _ = parse_index_page(INDEX_PAGE_NESTED_WRAPPER)
    assert price == 58644.63


def test_parse_index_page_without_common_board_ignores_generic_board():
    # Only the generic board is present (a different index): the
    # index parser must not fall back to it.
    price, fields = parse_index_page(INDEX_PAGE_GENERIC_BOARD_ONLY)
    assert price is None
    assert fields["前日終値"] == 57011.62


def test_parse_index_page_board_without_value_picks_up_nothing():
    # The board exists but holds no styled number: numbers behind the
    # board must not be picked up as the index value (fail-closed,
    # the same rule parse_jp_page already has for "---" days).
    price, fields = parse_index_page(INDEX_PAGE_BOARD_NO_VALUE)
    assert price is None
    assert fields["前日終値"] == 57011.62


def test_parse_index_page_board_dash_has_no_price():
    # The board's styled number shows "---": there is no price, and
    # the previous close from the data list is not the price.
    price, fields = parse_index_page(INDEX_PAGE_BOARD_DASH)
    assert price is None
    assert fields["前日終値"] == 57011.62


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

