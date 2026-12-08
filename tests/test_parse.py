"""Yahoo! Finance Japan page parsing.

The nightly fetch depends on this CSS-class based parsing; if Yahoo changes
its markup, these tests are the canary. Fixtures mimic the real page
structure (styled-number spans inside dt/dd data-list items).
"""
from app.main import parse_index_page, parse_jp_page, parse_profile_page
from app.yahoo import parse_stock_name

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


def test_parse_jp_page_price_and_fields():
    price, fields = parse_jp_page(JP_PAGE)
    assert price == 1000.0
    assert fields["前日終値"] == 990.0
    assert fields["始値"] == 995.0
    assert fields["高値"] == 1010.0
    assert fields["安値"] == 985.0
    assert fields["出来高"] == 123456.0
    assert fields["時価総額"] == 1234567.0
    assert fields["1株配当（会社予想）"] == 50.0
    assert fields["配当利回り（会社予想）"] == 5.0
    assert fields["PBR（実績）"] == 1.23


def test_parse_jp_page_per_plain_text():
    # PER has no styled-number span; it is read from the plain "xx.xx 倍".
    _, fields = parse_jp_page(JP_PAGE)
    assert fields["PER（会社予想）"] == 11.17


def test_parse_jp_page_missing_price():
    price, fields = parse_jp_page("<html><body>no board here</body></html>")
    assert price is None
    assert fields == {}


def test_parse_jp_page_duplicate_field_keeps_first():
    html = JP_PAGE.replace(
        "</dl>",
        '<dt class="_DataListItem__term_a"><span class="_DataListItem__name_b">前日終値</span></dt>'
        '<dd><span class="_StyledNumber__value_2">111</span></dd></dl>',
    )
    _, fields = parse_jp_page(html)
    assert fields["前日終値"] == 990.0


def test_parse_index_page_uses_common_price_board():
    # The generic board earlier in the page is a different index (TOPIX);
    # the Nikkei value must come from _CommonPriceBoard__price_.
    price, fields = parse_index_page(INDEX_PAGE)
    assert price == 58644.63
    assert fields["前日終値"] == 57011.62


def test_parse_index_page_missing():
    price, _ = parse_index_page("<html><body></body></html>")
    assert price is None

PROFILE_PAGE = """
<html><body><table>
<tr><th class="head">業種分類</th><td class="detail"><a href="https://finance.yahoo.co.jp/search/qi?ids=7050">銀行業</a></td></tr>
</table></body></html>
"""


def test_parse_profile_page():
    assert parse_profile_page(PROFILE_PAGE) == "銀行業"
    assert parse_profile_page("<html><body></body></html>") is None


# --- Fixtures modelled on the real page structure ---------------------
# The real quote page carries the current price in a
# _CommonPriceBoard__price_ element, preceded by a _PriceBoardMenu and
# followed by a price-change label, a PTS price and the data list.
# JP_PAGE above predates this structure (integer price, simple board),
# which is why it could not catch the decimal-price bug of 2026-11-27:
# the price regex captured only [\d,]+ followed by "<", so a price with
# a fractional part never matched at the price element and the scan
# walked on to the first integer styled number later in the page
# (the volume, the previous close, an integer-part-only element, ...).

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

JP_PAGE_INT_PART = """
<html><body>
<div class="_PriceBoardMenu__menu_a">メニュー</div>
<div class="_CommonPriceBoard__price_b">
  <span class="_StyledNumber__value_1">830.4</span>
</div>
<div class="_PriceBoard__subPrice_c">
  <span class="_StyledNumber__value_3">830</span>
</div>
<dl>
  <dt class="_DataListItem__term_a"><span class="_DataListItem__name_b">前日終値</span></dt>
  <dd class="_DataListItem__dd_c"><span class="_StyledNumber__value_2">825</span></dd>
  <dt class="_DataListItem__term_a"><span class="_DataListItem__name_b">始値</span></dt>
  <dd><span class="_StyledNumber__value_2">828</span></dd>
  <dt class="_DataListItem__term_a"><span class="_DataListItem__name_b">高値</span></dt>
  <dd><span class="_StyledNumber__value_2">835</span></dd>
  <dt class="_DataListItem__term_a"><span class="_DataListItem__name_b">安値</span></dt>
  <dd><span class="_StyledNumber__value_2">826</span></dd>
  <dt class="_DataListItem__term_a"><span class="_DataListItem__name_b">出来高</span></dt>
  <dd><span class="_StyledNumber__value_2">1,234,500</span></dd>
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


def test_parse_jp_page_decimal_price_is_not_the_volume():
    # Regression (2026-11-27): a close with a fractional part did not
    # match the price regex at the price element, and the scan walked
    # on to the volume, which was then stored as the close.
    price, _ = parse_jp_page(JP_PAGE_DECIMAL)
    assert price == 830.4


def test_parse_jp_page_all_decimal_fields():
    price, fields = parse_jp_page(JP_PAGE_DECIMAL)
    assert price == 830.4
    assert fields["前日終値"] == 825.3
    assert fields["始値"] == 828.0
    assert fields["高値"] == 835.2
    assert fields["安値"] == 826.5
    assert fields["出来高"] == 1234500.0


def test_parse_jp_page_decimal_price_is_not_its_integer_part():
    # Variant of the same bug: an element showing only the integer
    # part of the price sits right after the price board, and the
    # fractional part was silently dropped (830.4 stored as 830.0).
    price, _ = parse_jp_page(JP_PAGE_INT_PART)
    assert price == 830.4


def test_parse_jp_page_no_trade_day_has_no_price():
    # No trades today: the price board shows "---" and OHLC/volume are
    # "---" too. The previous close (still listed in the data list)
    # must not be mistaken for today's price.
    price, fields = parse_jp_page(JP_PAGE_NO_TRADE)
    assert price is None
    assert fields["前日終値"] == 3029.0
    assert "始値" not in fields
    assert "高値" not in fields
    assert "安値" not in fields
    assert "出来高" not in fields


# --- Parser migration (#238) -------------------------------------------
# The cases below define the behaviour the BeautifulSoup4 + html.parser
# implementation must have. The old regex implementation was sensitive
# to markup details a parser absorbs: attributes added after the class
# attribute (or the class attribute not coming first), whitespace and
# newlines inside elements, and wrapper elements around the styled
# number. Cases that already passed on the regex implementation pin the
# behaviour that had to be preserved; the rest were the red tests the
# migration turned green. Values split in the middle of an element are
# out of scope and are deliberately not defined here.

JP_PAGE_PRICE_EXTRA_ATTR = """
<html><body>
<div class="_CommonPriceBoard__price_b">
  <span class="_StyledNumber__value_1" data-kind="price">830.4</span>
</div>
<dl>
  <dt class="_DataListItem__term_a"><span class="_DataListItem__name_b">前日終値</span></dt>
  <dd><span class="_StyledNumber__value_2">825.3</span></dd>
</dl>
</body></html>
"""

JP_PAGE_FIELDS_EXTRA_ATTRS = """
<html><body>
<div class="_CommonPriceBoard__price_b">
  <span class="_StyledNumber__value_1">830.4</span>
</div>
<dl>
  <dt class="_DataListItem__term_a" data-kind="term"><span class="_DataListItem__name_b">前日終値</span></dt>
  <dd><span class="_StyledNumber__value_2">825.3</span></dd>
  <dt class="_DataListItem__term_a"><span class="_DataListItem__name_b" data-kind="name">始値</span></dt>
  <dd><span class="_StyledNumber__value_2">828.0</span></dd>
  <dt class="_DataListItem__term_a"><span class="_DataListItem__name_b">高値</span></dt>
  <dd><span class="_StyledNumber__value_2" data-kind="value">835.2</span></dd>
</dl>
</body></html>
"""

JP_PAGE_ATTRS_REORDERED = """
<html><body>
<div data-kind="board" id="price-board" class="_CommonPriceBoard__price_b">
  <span data-kind="price" class="_StyledNumber__value_1">830.4</span>
</div>
<dl>
  <dt data-kind="term" class="_DataListItem__term_a"><span data-kind="name" class="_DataListItem__name_b">前日終値</span></dt>
  <dd data-kind="dd"><span data-kind="value" class="_StyledNumber__value_2">825.3</span></dd>
</dl>
</body></html>
"""

JP_PAGE_OLD_LAYOUT_EXTRA_ATTR = """
<html><body>
<div class="_PriceBoard__main_x">
  <span class="_StyledNumber__value_1" data-kind="price">1,000</span>
</div>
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

JP_PAGE_WHITESPACE_VALUES = """
<html><body>
<div class="_CommonPriceBoard__price_b">
  <span class="_StyledNumber__value_1">
    830.4
  </span>
</div>
<dl>
  <dt class="_DataListItem__term_a"><span class="_DataListItem__name_b">前日終値</span></dt>
  <dd>
    <span class="_StyledNumber__value_2">
      825.3
    </span>
  </dd>
</dl>
</body></html>
"""

JP_PAGE_WHITESPACE_NAME = """
<html><body>
<div class="_CommonPriceBoard__price_b">
  <span class="_StyledNumber__value_1">830.4</span>
</div>
<dl>
  <dt class="_DataListItem__term_a"><span class="_DataListItem__name_b">
    前日終値
  </span></dt>
  <dd><span class="_StyledNumber__value_2">825.3</span></dd>
</dl>
</body></html>
"""

JP_PAGE_TAG_WHITESPACE = """
<html><body>
<div class="_CommonPriceBoard__price_b">
  <span class="_StyledNumber__value_1" >830.4</span>
</div>
</body></html>
"""

JP_PAGE_NESTED_WRAPPERS = """
<html><body>
<div class="_CommonPriceBoard__price_b">
  <span class="price-wrap"><span class="_StyledNumber__value_1">830.4</span></span>
</div>
<dl>
  <dt class="_DataListItem__term_a"><span class="_DataListItem__name_b">前日終値</span></dt>
  <dd><span class="value-wrap"><span class="_StyledNumber__value_2">825.3</span></span></dd>
</dl>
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

PROFILE_PAGE_PLAIN_TEXT = """
<html><body><table>
<tr><th class="head">業種分類</th><td class="detail">銀行業</td></tr>
</table></body></html>
"""

PROFILE_PAGE_WHITESPACE = """
<html><body><table>
<tr><th class="head">業種分類</th>
<td class="detail">
  <a href="https://finance.yahoo.co.jp/search/qi?ids=7050">銀行業</a>
</td></tr>
</table></body></html>
"""

PROFILE_PAGE_WRAPPED_LINK = """
<html><body><table>
<tr><th class="head">業種分類</th><td class="detail"><span class="industry-wrap"><a href="https://finance.yahoo.co.jp/search/qi?ids=7050">銀行業</a></span></td></tr>
</table></body></html>
"""

PROFILE_PAGE_EMPTY_VALUE = """
<html><body><table>
<tr><th class="head">業種分類</th><td class="detail"></td></tr>
</table></body></html>
"""


def test_parse_jp_page_price_styled_number_with_extra_attribute():
    # An attribute added after the class attribute on the price's
    # styled-number span must not hide the price.
    price, fields = parse_jp_page(JP_PAGE_PRICE_EXTRA_ATTR)
    assert price == 830.4
    assert fields["前日終値"] == 825.3


def test_parse_jp_page_fields_with_extra_attributes():
    # Extra attributes on the dt, on the name span and on a dd's
    # styled-number span must not drop the fields.
    price, fields = parse_jp_page(JP_PAGE_FIELDS_EXTRA_ATTRS)
    assert price == 830.4
    assert fields["前日終値"] == 825.3
    assert fields["始値"] == 828.0
    assert fields["高値"] == 835.2


def test_parse_jp_page_attribute_order_changed():
    # Attributes in a different order (class not first) are still the
    # same elements.
    price, fields = parse_jp_page(JP_PAGE_ATTRS_REORDERED)
    assert price == 830.4
    assert fields["前日終値"] == 825.3


def test_parse_jp_page_old_layout_styled_number_with_extra_attribute():
    # The old-layout fallback (no common price board) has the same
    # obligation for the first styled number after _PriceBoard.
    price, _ = parse_jp_page(JP_PAGE_OLD_LAYOUT_EXTRA_ATTR)
    assert price == 1000.0


def test_parse_index_page_price_board_with_extra_attribute():
    price, fields = parse_index_page(INDEX_PAGE_BOARD_EXTRA_ATTR)
    assert price == 58644.63
    assert fields["前日終値"] == 57011.62


def test_parse_index_page_price_board_class_between_attributes():
    # The class attribute with attributes on both sides is still the
    # common price board.
    price, _ = parse_index_page(INDEX_PAGE_BOARD_CLASS_IN_MIDDLE)
    assert price == 58644.63


def test_parse_jp_page_whitespace_around_styled_number_values():
    # Newlines and indentation inside the styled-number elements are
    # not part of the values.
    price, fields = parse_jp_page(JP_PAGE_WHITESPACE_VALUES)
    assert price == 830.4
    assert fields["前日終値"] == 825.3


def test_parse_jp_page_whitespace_around_field_name():
    # Whitespace around the label text is not part of the field name.
    _, fields = parse_jp_page(JP_PAGE_WHITESPACE_NAME)
    assert fields["前日終値"] == 825.3


def test_parse_jp_page_whitespace_before_tag_close():
    # A space before the closing bracket of the styled-number tag
    # must not hide the price.
    price, _ = parse_jp_page(JP_PAGE_TAG_WHITESPACE)
    assert price == 830.4


def test_parse_jp_page_styled_numbers_nested_in_wrappers():
    # Wrapper elements between the price board / dd and the styled
    # number must not hide the values.
    price, fields = parse_jp_page(JP_PAGE_NESTED_WRAPPERS)
    assert price == 830.4
    assert fields["前日終値"] == 825.3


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


def test_parse_profile_page_plain_text_without_link():
    # The industry name may be plain text in the td, with no <a>.
    assert parse_profile_page(PROFILE_PAGE_PLAIN_TEXT) == "銀行業"


def test_parse_profile_page_whitespace_between_cells():
    # A newline between </th> and <td>, and whitespace inside the td
    # before the link, must not hide the industry name.
    assert parse_profile_page(PROFILE_PAGE_WHITESPACE) == "銀行業"


def test_parse_profile_page_industry_wrapped_in_element():
    # A wrapper element between the td and the link must not hide
    # the industry name.
    assert parse_profile_page(PROFILE_PAGE_WRAPPED_LINK) == "銀行業"


def test_parse_profile_page_empty_industry_value():
    assert parse_profile_page(PROFILE_PAGE_EMPTY_VALUE) is None


JP_PAGE_WITH_TITLE = """
<html><head>
<title>新日本製薬(株)【9999】：株価・株式情報 - Yahoo!ファイナンス</title>
</head><body></body></html>
"""


def test_parse_stock_name_from_title():
    # The <title> carries the company name before the 【code】 marker,
    # in the same form the live Yahoo! Finance Japan pages use.
    assert parse_stock_name(JP_PAGE_WITH_TITLE, "9999") == "新日本製薬(株)"


def test_parse_stock_name_missing_returns_none():
    # JP_PAGE has no <title> with the 【code】 marker at all.
    assert parse_stock_name(JP_PAGE, "9999") is None


def test_parse_stock_name_other_code_returns_none():
    # A title for a different code must not be read as this code's name.
    assert parse_stock_name(JP_PAGE_WITH_TITLE, "8888") is None


def test_parse_jp_page_per_with_thousands_separator_and_decimal():
    # PER extraction semantics pinned for the regex simplification
    # (python:S8786): a comma-grouped value with decimals, as in
    # "（連）1,234.56 倍", must read as 1234.56 — commas are grouping
    # separators, not decimal points.
    html = JP_PAGE.replace("（連）11.17 倍", "（連）1,234.56 倍")
    _, fields = parse_jp_page(html)
    assert fields["PER（会社予想）"] == 1234.56


def test_parse_jp_page_per_with_thousands_separator_integer():
    # Same pinning for an integer PER with a thousands separator:
    # "（連）2,500 倍" must read as 2500.0.
    html = JP_PAGE.replace("（連）11.17 倍", "（連）2,500 倍")
    _, fields = parse_jp_page(html)
    assert fields["PER（会社予想）"] == 2500.0
