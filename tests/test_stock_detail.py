"""銘柄詳細画面（GET /stocks/{銘柄コード}）の本体表示と判断の即時保存。

仕様の正は docs/screens/stock-detail.md（PR #346 でモック確定時の
決定を反映済み）。本画面は未実装であり、本ファイルのテストは
「画面が存在しない／期待する表示が無い」という理由で失敗する
（赤）ことが期待動作である。

今回の範囲:
1. GET /stocks/{code} の表示（節立て／ヘッダ／保有の状態／
   判断／配当・優待の事実／履歴／操作の
   見出しと表の存在・初期値まで。訂正と実績に合わせるの実行
   自体は test_stock_detail_actions.py で押さえ、ここでは操作
   ボタンが有効で実行に配線されていることまで）。
2. 判断の即時保存: 画面固有の HTTP 経路は実装担当の設計に
   委ねられるため、ここでは既存 API（PUT /api/v1/stock-judgments
   /{code}、PUT /api/v1/candidates/{code}）経由で保存した結果が
   詳細画面の表示に正しく反映されることと、判断日・判断更新日の
   更新規則（実際に変化したときだけ当日 JST へ更新）を押さえる。
   画面固有の即時保存経路が決まれば、その経路に対するテストを
   ここへ追加する（申し送りは結果ファイル参照）。

数値の期待値は既存の整形（app.formatting: fmt_price／fmt_yen／
fmt_signed／fmt_pct）の出力形に合わせる。日付は ISO 形式
（2026-01-05）とスラッシュ形式（2026/01/05）のどちらでも
よいとし、両形式を許容するヘルパーで確認する。

配当・優待の事実の期待値:
- 1株配当は最新開示の配当予想（Issue #577）。
- 配当利回り= 1株配当 ÷ 現在値。
- 優待込み利回り: 保有ありは
  （配当×保有株数＋優待体感額）÷（現在値×保有株数）、
  保有なしは単元100株仮定で
  （配当×100＋優待体感額）÷（現在値×100）。
"""
import html as html_lib
import importlib
import re
from datetime import date, datetime

from conftest import seed_dividend, seed_settings

from app.config import JST

FROZEN_MOMENT = datetime(2026, 12, 10, 12, 0, tzinfo=JST)
FROZEN_DATE = date(2026, 12, 10)
SENTINEL_DATE = date(2020, 1, 1)

BROKER_A = "テスト証券"
BROKER_B = "他証券"

HELD_CODE = "1111"
MASTER_ONLY_CODE = "2222"
CANDIDATE_ONLY_CODE = "3333"
MULTI_KEY_CODE = "4444"
JUDGMENT_CODE = "5555"

BUY_HEADERS = ["注文日", "約定日", "約定状態", "口座", "証券会社",
               "買い単価", "約定株数", "注文株数", "方針", "買い契機",
               "メモ"]
SALE_HEADERS = ["注文日", "約定日", "約定状態", "口座", "証券会社",
                "売り単価", "約定株数", "注文株数", "損益額", "メモ"]
EVENT_HEADERS = ["発生日", "証券会社", "口座区分", "種別", "発生源",
                 "内容", "適用後の保有"]
SECTION_ORDER = ["保有の状態", "判断",
                 "配当・優待の事実", "履歴", "操作"]


# ---------------------------------------------------------------- helpers

def _text(raw_html):
    """タグを落として空白を正規化したテキスト。"""
    stripped = re.sub(r"<[^>]+>", " ", raw_html)
    return re.sub(r"\s+", " ", html_lib.unescape(stripped)).strip()


def _headings(raw_html, level):
    return [
        _text(m.group(1))
        for m in re.finditer(
            rf"<h{level}[^>]*>(.*?)</h{level}>", raw_html, re.S)
    ]


def _section(raw_html, title):
    """見出し title を持つ h2 節の HTML（次の h2 の手前まで）。"""
    matches = list(re.finditer(r"<h2[^>]*>(.*?)</h2>", raw_html, re.S))
    for i, m in enumerate(matches):
        if title in _text(m.group(1)):
            end = matches[i + 1].start() if i + 1 < len(matches) else len(raw_html)
            return raw_html[m.start():end]
    raise AssertionError(f"節「{title}」の見出し（h2）がありません")


def _tables(section_html):
    """節内の表を (見出しセルのリスト, データ行のセルリスト) で返す。"""
    tables = []
    for table_html in re.findall(r"<table[^>]*>(.*?)</table>",
                                  section_html, re.S):
        headers = [_text(c) for c in re.findall(
            r"<th[^>]*>(.*?)</th>", table_html, re.S)]
        rows = []
        for row_html in re.findall(r"<tr[^>]*>(.*?)</tr>", table_html, re.S):
            cells = [_text(c) for c in re.findall(
                r"<td[^>]*>(.*?)</td>", row_html, re.S)]
            if cells:
                rows.append(cells)
        tables.append((headers, rows))
    return tables


def _has_date(text, iso_date):
    """ISO 形式でもスラッシュ形式でもよい日付の有無。"""
    return iso_date in text or iso_date.replace("-", "/") in text


def _checked_values(section_html, input_name):
    """name が input_name の input のうち checked なものの value 集合。"""
    checked = set()
    for tag in re.findall(r"<input[^>]*>", section_html):
        if f'name="{input_name}"' not in tag:
            continue
        m = re.search(r'value="([^"]*)"', tag)
        if m and "checked" in tag:
            checked.add(m.group(1))
    return checked


def _freeze_judgment_clocks(monkeypatch):
    """判断まわりのモジュールの datetime を固定する。

    conftest.freeze_fetch_time の流儀（FrozenDateTime で now() を
    固定）に倣う。datetime 属性を持たないモジュールは対象外。
    """
    class FrozenDateTime(datetime):
        @classmethod
        def now(cls, tz=None):
            if tz is None:
                return FROZEN_MOMENT.replace(tzinfo=None)
            return FROZEN_MOMENT.astimezone(tz)

    for name in ("app.core.judgments", "app.core.candidates",
                 "app.services", "app.main", "app.routes.master"):
        module = importlib.import_module(name)
        if hasattr(module, "datetime"):
            monkeypatch.setattr(module, "datetime", FrozenDateTime)


# ---------------------------------------------------------------- seeds

def _seed_stock(db, code, name):
    db.execute(
        "INSERT INTO stocks(code, name, market) VALUES (%s, %s, '東証')"
        " ON CONFLICT(code) DO NOTHING",
        (code, name),
    )


def _seed_price(db, code, price, prev_close=None):
    db.execute(
        "INSERT INTO daily_snapshots(code, snap_date, close_price,"
        " prev_close) VALUES (%s, '2026-12-01', %s, %s)",
        (code, price, prev_close),
    )


def _seed_holding(db, code, account_type="特定", broker=BROKER_A,
                  avg_price=800, shares=100):
    if broker:
        db.execute(
            "INSERT INTO brokers(name) VALUES (%s)"
            " ON CONFLICT(name) DO NOTHING",
            (broker,),
        )
    db.execute(
        "INSERT INTO holdings(code, account_type, broker, avg_price,"
        " shares) VALUES (%s, %s, %s, %s, %s)",
        (code, account_type, broker, avg_price, shares),
    )


def _seed_master(db, code, dividend=None, benefit_value=None,
                 benefit_status=None, benefit_desc=None):
    if dividend is not None:
        seed_dividend(db, code, dividend)
    if benefit_status is not None or benefit_value is not None \
            or benefit_desc is not None:
        db.execute(
            "INSERT INTO benefits(code, benefit_status, benefit_value,"
            " benefit_desc) VALUES (%s, %s, %s, %s)",
            (code, benefit_status or "未設定", benefit_value, benefit_desc),
        )


def _seed_judgment(db, code, policy="値上がり・配当",
                   note="長期で持つ", funding_target=True,
                   judgment_on=date(2026, 11, 15)):
    db.execute(
        "INSERT INTO stock_judgments(code, judgment_on, judgment_note,"
        " policy, funding_target) VALUES (%s, %s, %s, %s, %s)",
        (code, judgment_on, note, policy, funding_target),
    )


def _seed_candidate(db, code, policy="優待", priority="B",
                    target_price=950, memo="下がったら買う",
                    judgment_updated_on=date(2026, 11, 25)):
    db.execute(
        "INSERT INTO candidates(code, priority) VALUES (%s, %s)",
        (code, priority),
    )
    db.execute(
        "INSERT INTO stock_judgments(code, policy, memo, target_price,"
        " judgment_updated_on) VALUES (%s, %s, %s, %s, %s)"
        " ON CONFLICT(code) DO UPDATE SET"
        " policy = COALESCE(EXCLUDED.policy, stock_judgments.policy),"
        " memo = EXCLUDED.memo, target_price = EXCLUDED.target_price,"
        " judgment_updated_on = EXCLUDED.judgment_updated_on",
        (code, policy, memo, target_price, judgment_updated_on),
    )


def _seed_held_stock(db):
    """保有あり・判断あり・マスタありの基準銘柄（単一キー）。

    現在値 1,100（前日終値 1,000）、平均取得単価 800 × 100株:
    評価額 110,000／損益 +30,000／損益率 37.50%。
    配当は 50・優待体感額 5,000:
    配当利回り 50/1100 = 4.55%、優待込み利回り
    (50*100+5000)/(1100*100) = 9.09%。
    """
    _seed_stock(db, HELD_CODE, "詳細テスト銘柄")
    _seed_price(db, HELD_CODE, 1100, prev_close=1000)
    _seed_holding(db, HELD_CODE)
    _seed_master(db, HELD_CODE, dividend=50, benefit_value=5000,
                 benefit_status="あり", benefit_desc="クオカード500円分")
    _seed_judgment(db, HELD_CODE)
    db.commit()


def _seed_master_only_stock(db):
    """保有なし・マスタのみの銘柄。

    現在値 2,000、配当は 30、
    優待体感額 3,000: 配当利回り 30/2000 = 1.50%、優待込み利回り
    （単元100株仮定）(30*100+3000)/(2000*100) = 3.00%。
    """
    _seed_stock(db, MASTER_ONLY_CODE, "マスタのみ銘柄")
    _seed_price(db, MASTER_ONLY_CODE, 2000)
    _seed_master(db, MASTER_ONLY_CODE, dividend=30,
                 benefit_value=3000, benefit_status="あり",
                 benefit_desc="食事券")
    db.commit()


def _seed_candidate_only_stock(db):
    """保有なし・購入候補のみの銘柄。"""
    _seed_stock(db, CANDIDATE_ONLY_CODE, "候補のみ銘柄")
    _seed_price(db, CANDIDATE_ONLY_CODE, 2000)
    _seed_candidate(db, CANDIDATE_ONLY_CODE, policy="配当", priority="A",
                    target_price=1800, memo="候補メモ",
                    judgment_updated_on=date(2026, 11, 20))
    db.commit()


def _seed_history(db):
    """基準銘柄の売買とイベント列。

    イベントは発生日の降順に投入し、表示が昇順になることを見る。
    """
    db.execute(
        "INSERT INTO buy_lots(code, name, avg_price, shares,"
        " trigger_note, note, status,"
        " account_type, broker, order_start_date, executed_date,"
        " executed_shares) VALUES (%s, '詳細テスト銘柄', 900, 100,"
        " '決算', '買いメモ', '約定済', '特定',"
        " %s, '2026-01-05', '2026-01-06', 100)",
        (HELD_CODE, BROKER_A),
    )
    db.execute(
        "INSERT INTO sales(code, name, buy_price, sell_price,"
        " sell_shares, executed_shares, order_start_date, executed_date,"
        " profit, status, memo, account_type, broker)"
        " VALUES (%s, '詳細テスト銘柄', 800, 1050, 20, 20,"
        " '2026-03-02', '2026-03-03', 5000, '約定済', '売りメモ',"
        " '特定', %s)",
        (HELD_CODE, BROKER_A),
    )
    # 発生日の遅いイベントを先に投入する（並びは投入順ではない）。
    db.execute(
        "INSERT INTO holding_events(code, account_type, broker, kind,"
        " source_type, event_date, delta_shares, price, shares_before,"
        " shares_after, avg_price_before, avg_price_after)"
        " VALUES (%s, '特定', %s, 'add', 'manual', '2026-02-01', 50,"
        " 900, 100, 150, 800, 833.33)",
        (HELD_CODE, BROKER_A),
    )
    db.execute(
        "INSERT INTO holding_events(code, account_type, broker, kind,"
        " source_type, event_date, abs_shares, abs_avg_price,"
        " shares_after, avg_price_after)"
        " VALUES (%s, '特定', %s, 'baseline', 'manual', '2026-01-10',"
        " 100, 800, 100, 800)",
        (HELD_CODE, BROKER_A),
    )
    db.commit()


def _get_page(client, db, code):
    seed_settings(db)
    r = client.get(f"/stocks/{code}")
    assert r.status_code == 200, r.status_code
    return r.text


# ------------------------------------------------------------ 画面の存在と404

def test_page_returns_200_for_held_stock(client, db):
    _seed_held_stock(db)
    seed_settings(db)
    r = client.get(f"/stocks/{HELD_CODE}")
    assert r.status_code == 200, r.status_code


def test_unknown_code_is_404(client, db):
    seed_settings(db)
    r = client.get("/stocks/9998")
    assert r.status_code == 404, r.status_code


def test_master_only_code_returns_200(client, db):
    _seed_master_only_stock(db)
    seed_settings(db)
    r = client.get(f"/stocks/{MASTER_ONLY_CODE}")
    assert r.status_code == 200, r.status_code


def test_candidate_only_code_returns_200(client, db):
    _seed_candidate_only_stock(db)
    seed_settings(db)
    r = client.get(f"/stocks/{CANDIDATE_ONLY_CODE}")
    assert r.status_code == 200, r.status_code


# ------------------------------------------------------------ 節立てとヘッダ

def test_section_order_for_held_and_candidate(client, db):
    _seed_held_stock(db)
    _seed_candidate(db, HELD_CODE)
    db.commit()
    page = _get_page(client, db, HELD_CODE)
    h2 = _headings(page, 2)
    positions = []
    for title in SECTION_ORDER:
        assert any(title in h for h in h2), f"節「{title}」がありません: {h2}"
        positions.append(next(i for i, h in enumerate(h2) if title in h))
    assert positions == sorted(positions), (
        f"節の並びが仕様と違います: {h2}")


def test_page_heading_shows_stock(client, db):
    _seed_held_stock(db)
    page = _get_page(client, db, HELD_CODE)
    h1 = _headings(page, 1)
    assert any("詳細テスト銘柄" in h or HELD_CODE in h for h in h1), h1


def test_header_shows_code_yahoo_link_name_price_and_change(client, db):
    _seed_held_stock(db)
    page = _get_page(client, db, HELD_CODE)
    header = page[:page.index("保有の状態")]
    assert f"https://finance.yahoo.co.jp/quote/{HELD_CODE}" in header
    assert HELD_CODE in _text(header)
    assert "詳細テスト銘柄" in _text(header)
    text = _text(header)
    assert "1,100" in text  # 現在値
    assert "+100" in text  # 前日比（差額）
    assert "10.00%" in text  # 前日比（率）


# ------------------------------------------------------------ 保有の状態

def test_holdings_single_key_row_values(client, db):
    _seed_held_stock(db)
    page = _get_page(client, db, HELD_CODE)
    section = _section(page, "保有の状態")
    tables = _tables(section)
    assert len(tables) == 1, tables
    headers, rows = tables[0]
    assert headers == ["口座区分", "証券会社", "保有株数", "平均取得単価",
                       "評価額", "損益額", "損益率"], headers
    assert len(rows) == 1, rows
    row = rows[0]
    assert row[0] == "特定"
    assert row[1] == BROKER_A
    assert row[2] == "100"
    assert row[3] == "800"
    assert row[4] == "110,000"
    assert row[5] == "+30,000"
    assert row[6] == "37.50%"


def test_holdings_single_key_has_no_total_row(client, db):
    _seed_held_stock(db)
    page = _get_page(client, db, HELD_CODE)
    section = _section(page, "保有の状態")
    assert "合計" not in _text(section)


def test_holdings_multiple_keys_total_row(client, db):
    _seed_stock(db, MULTI_KEY_CODE, "複数キー銘柄")
    _seed_price(db, MULTI_KEY_CODE, 1000)
    _seed_holding(db, MULTI_KEY_CODE, account_type="特定",
                  broker=BROKER_A, avg_price=800, shares=100)
    _seed_holding(db, MULTI_KEY_CODE, account_type="NISA",
                  broker=BROKER_B, avg_price=1200, shares=50)
    db.commit()
    page = _get_page(client, db, MULTI_KEY_CODE)
    section = _section(page, "保有の状態")
    _headers, rows = _tables(section)[0]
    assert len(rows) == 3, rows  # 内訳2行 + 合計行
    by_broker = {r[1]: r for r in rows[:2]}
    assert by_broker[BROKER_A][4] == "100,000"
    assert by_broker[BROKER_A][5] == "+20,000"
    assert by_broker[BROKER_A][6] == "25.00%"
    assert by_broker[BROKER_B][4] == "50,000"
    assert by_broker[BROKER_B][5] == "-10,000"
    assert by_broker[BROKER_B][6] == "-16.67%"
    total = rows[2]
    assert "合計" in " ".join(total)
    joined = " ".join(total)
    assert "150" in joined  # 合計株数
    assert "150,000" in joined  # 評価額合計
    assert "10,000" in joined  # 損益額の合計（+10,000）
    # 加重平均の平均取得単価: (800*100 + 1200*50) / 150 = 933.33
    assert "933.33" in joined
    # 合計ベースの損益率: 10,000 / 140,000 = 7.14%
    assert "7.14%" in joined


def test_holdings_none_shows_no_holding_and_no_table(client, db):
    _seed_master_only_stock(db)
    page = _get_page(client, db, MASTER_ONLY_CODE)
    section = _section(page, "保有の状態")
    assert "保有なし" in _text(section)
    assert "<table" not in section


# ------------------------------------------------------------ 判断

def test_judgment_section_shows_values_for_held(client, db):
    _seed_held_stock(db)
    page = _get_page(client, db, HELD_CODE)
    section = _section(page, "判断")
    text = _text(section)
    # 方針は選択式（値上がり／配当／優待）で、保存値が選ばれている
    for option in ("値上がり", "配当", "優待"):
        assert option in text
    assert "長期で持つ" in text  # 判断メモ
    # 売却候補フラグ（funding_target=True）が分かる表示・状態がある
    assert "売却候補" in text
    assert "checked" in section or "候補" in text
    # 判断日（手入力ではなく自動更新された日）が表示される
    assert _has_date(text, "2026-11-15")
    # 保有ありでは編集不可の理由文は出ない
    assert "保有していないため、判断メモと売却候補は編集できません。方針は銘柄に対して1つで、保有・購入候補のどちらでも編集できます。" not in text


def test_judgment_has_no_manual_date_input(client, db):
    _seed_held_stock(db)
    page = _get_page(client, db, HELD_CODE)
    section = _section(page, "判断")
    assert 'type="date"' not in section


def test_judgment_not_editable_when_not_held(client, db):
    _seed_master_only_stock(db)
    page = _get_page(client, db, MASTER_ONLY_CODE)
    section = _section(page, "判断")
    text = _text(section)
    # フォーム自体は表示し、編集不可の理由を明記する
    assert "保有していないため、判断メモと売却候補は編集できません。方針は銘柄に対して1つで、保有・購入候補のどちらでも編集できます。" in text
    assert "disabled" in section


# ------------------------------------------------- 判断（購入候補の項目）

def test_candidate_section_absent_when_not_candidate(client, db):
    _seed_held_stock(db)
    page = _get_page(client, db, HELD_CODE)
    # 判断節に購入候補の項目が出ないこと（株価推移の説明文には
    # 希望購入価格の線への言及があるため、節に絞って判定する）
    assert "希望購入価格" not in _text(_section(page, "判断"))


def test_candidate_section_shows_values(client, db):
    _seed_candidate_only_stock(db)
    page = _get_page(client, db, CANDIDATE_ONLY_CODE)
    section = _section(page, "判断")
    text = _text(section)
    assert "配当" in text  # 方針
    assert "A" in text  # 優先度
    # 希望購入価格は入力欄の値としてのみ表示する（要対応-3で静的表示を除去）
    assert re.search(r'name="c_target_price" value="1800"', section)
    assert "候補メモ" in text  # メモ
    assert _has_date(text, "2026-11-20")  # 判断更新日


def test_both_judgment_sections_when_held_and_candidate(client, db):
    _seed_held_stock(db)
    _seed_candidate(db, HELD_CODE)
    db.commit()
    page = _get_page(client, db, HELD_CODE)
    h2 = _headings(page, 2)
    assert sum("判断" == h.strip() for h in h2) == 1, h2
    section = _section(page, "判断")
    text = _text(section)
    assert "下がったら買う" in text
    assert _has_date(text, "2026-11-25")


# ------------------------------------------------------------ 配当・優待の事実

def test_dividend_and_yields_held(client, db):
    _seed_held_stock(db)
    page = _get_page(client, db, HELD_CODE)
    section = _section(page, "配当・優待の事実")
    text = _text(section)
    # 1株配当は最新開示の配当予想（50）
    assert "50" in text
    assert "4.55%" in text  # 配当利回り: 50 / 1,100
    assert "9.09%" in text  # 優待込み: (50*100+5000) / (1,100*100)
    # 優待体感額・内容はその場編集の入力欄の値（Issue #608）
    assert 'name="benefit_value" min="0" step="any" value="5000"' in section
    assert "あり" in text  # 優待の状態
    assert 'value="クオカード500円分"' in section  # 優待の内容


def test_dividend_and_yields_not_held(client, db):
    _seed_master_only_stock(db)
    page = _get_page(client, db, MASTER_ONLY_CODE)
    section = _section(page, "配当・優待の事実")
    text = _text(section)
    # 1株配当は最新開示の配当予想（30）
    assert "30" in text
    assert "1.50%" in text  # 配当利回り: 30 / 2,000
    # 優待込みは単元100株仮定: (30*100+3000) / (2,000*100)
    assert "3.00%" in text
    # 優待体感額・内容はその場編集の入力欄の値（Issue #608）
    assert 'name="benefit_value" min="0" step="any" value="3000"' in section
    assert "あり" in text
    assert 'value="食事券"' in section


# ------------------------------------------------------------ 履歴

def test_history_buy_table_headers_and_values(client, db):
    _seed_held_stock(db)
    _seed_history(db)
    page = _get_page(client, db, HELD_CODE)
    section = _section(page, "履歴")
    assert "買い注文" in _text(section)
    tables = _tables(section)
    assert len(tables) >= 3, tables
    headers, rows = tables[0]
    assert headers == BUY_HEADERS, headers
    assert len(rows) == 1, rows
    row_text = " ".join(rows[0])
    assert _has_date(row_text, "2026-01-05")  # 注文日
    assert _has_date(row_text, "2026-01-06")  # 約定日
    assert "約定済" in row_text
    assert "特定" in row_text
    assert BROKER_A in row_text
    assert "900" in row_text  # 買い単価
    assert "配当" in row_text  # 方針
    assert "決算" in row_text  # 買い契機
    assert "買いメモ" in row_text


def test_history_sale_table_headers_and_values(client, db):
    _seed_held_stock(db)
    _seed_history(db)
    page = _get_page(client, db, HELD_CODE)
    section = _section(page, "履歴")
    assert "売り注文" in _text(section)
    tables = _tables(section)
    assert len(tables) >= 3, tables
    headers, rows = tables[1]
    assert headers == SALE_HEADERS, headers
    assert len(rows) == 1, rows
    row_text = " ".join(rows[0])
    assert _has_date(row_text, "2026-03-02")  # 注文日
    assert _has_date(row_text, "2026-03-03")  # 約定日
    assert "約定済" in row_text
    assert "1,050" in row_text or "1050" in row_text  # 売り単価
    assert "5,000" in row_text  # 損益
    assert "売りメモ" in row_text


def test_history_events_headers_order_and_no_extra_columns(client, db):
    _seed_held_stock(db)
    _seed_history(db)
    page = _get_page(client, db, HELD_CODE)
    section = _section(page, "履歴")
    assert "イベント列" in _text(section)
    tables = _tables(section)
    assert len(tables) >= 3, tables
    headers, rows = tables[2]
    # 7列ちょうど。記録日時と状態の列は無い
    assert headers == EVENT_HEADERS, headers
    assert "記録日時" not in headers
    assert "状態" not in headers
    # 並びは発生日の昇順（投入は降順に行っている）
    assert len(rows) == 2, rows
    assert _has_date(" ".join(rows[0]), "2026-01-10")
    assert _has_date(" ".join(rows[1]), "2026-02-01")
    first = " ".join(rows[0])
    assert BROKER_A in first
    assert "特定" in first
    assert "保有状態" in first  # 種別（baseline の表示名）
    assert "手動" in first  # 発生源（manual の表示名）
    assert "100株" in first  # 内容／適用後の保有


# ------------------------------------------------------------ 操作

def test_operations_section_tables_and_initial_values(client, db):
    _seed_held_stock(db)
    page = _get_page(client, db, HELD_CODE)
    section = _section(page, "操作")
    text = _text(section)
    assert "保有状態の訂正" in text
    assert "実績に合わせる" in text
    # 各見出しの「？」説明（どういうときに使うか／実行すると何が起こるか）
    assert "証券会社の実績とアプリの保有が食い違うときに使う" in page
    assert "証券会社の現在の保有内容に合わせて" in page
    tables = _tables(section)
    assert len(tables) >= 2, tables
    # 訂正の表: 行はキーごとで、初期値は現在の保有（100株／800）
    correction_headers, correction_rows = tables[0]
    assert "発生日" in correction_headers
    assert "株数" in correction_headers
    assert "平均取得単価" in correction_headers
    assert len(correction_rows) >= 1
    assert "訂正する" in text
    assert "合わせる" in text
    assert re.search(r'value="100"', section)
    assert re.search(r'value="800(\.0+)?"', section)


def test_operations_absent_when_not_held(client, db):
    _seed_master_only_stock(db)
    page = _get_page(client, db, MASTER_ONLY_CODE)
    text = _text(page)
    assert "訂正する" not in text
    assert "合わせる" not in text


# ------------------------------------------------------------ 判断の即時保存
# 既存 API 経由の保存が詳細画面へ反映されることと、判断日・
# 判断更新日の更新規則（実際に変化したときだけ当日 JST へ更新）。

def _seed_judgment_target(db):
    _seed_stock(db, JUDGMENT_CODE, "判断テスト銘柄")
    _seed_price(db, JUDGMENT_CODE, 1000)
    _seed_holding(db, JUDGMENT_CODE)
    db.commit()


def test_judgment_save_via_api_reflected_on_detail(client, db, monkeypatch):
    _freeze_judgment_clocks(monkeypatch)
    _seed_judgment_target(db)
    r = client.put(f"/api/v1/stock-judgments/{JUDGMENT_CODE}", json={
        "policy": "配当・優待", "judgment_note": "API経由のメモ",
        "funding_target": True,
    })
    assert r.status_code == 200, r.status_code
    assert r.json()["judgment_on"] == FROZEN_DATE.isoformat()
    page = _get_page(client, db, JUDGMENT_CODE)
    section = _section(page, "判断")
    text = _text(section)
    # 方針は文字列表示ではなくチェックボックスのチェック状態で確認する
    # （方針文字列を表示する span は削除済み。新仕様テスト
    # test_holdings_actions_cleanup.py の検証方法に合わせる）
    assert _checked_values(section, "policy_part") == {"配当", "優待"}
    assert "API経由のメモ" in text
    assert _has_date(text, FROZEN_DATE.isoformat())


def test_judgment_change_updates_judgment_on(client, db, monkeypatch):
    _freeze_judgment_clocks(monkeypatch)
    _seed_judgment_target(db)
    _seed_judgment(db, JUDGMENT_CODE, policy="配当", note="前のメモ",
                   funding_target=False, judgment_on=SENTINEL_DATE)
    db.commit()
    r = client.put(f"/api/v1/stock-judgments/{JUDGMENT_CODE}",
                   json={"judgment_note": "変えたメモ"})
    assert r.status_code == 200, r.status_code
    assert r.json()["judgment_on"] == FROZEN_DATE.isoformat()
    assert r.json()["policy"] == "配当"  # 送らなかった項目は保持される


def test_judgment_no_change_keeps_judgment_on(client, db, monkeypatch):
    _freeze_judgment_clocks(monkeypatch)
    _seed_judgment_target(db)
    _seed_judgment(db, JUDGMENT_CODE, policy="配当", note="同じメモ",
                   funding_target=False, judgment_on=SENTINEL_DATE)
    db.commit()
    r = client.put(f"/api/v1/stock-judgments/{JUDGMENT_CODE}", json={
        "policy": "配当", "judgment_note": "同じメモ",
        "funding_target": False,
    })
    assert r.status_code == 200, r.status_code
    assert r.json()["judgment_on"] == SENTINEL_DATE.isoformat()


def test_judgment_funding_target_toggle_updates_date(client, db,
                                                     monkeypatch):
    _freeze_judgment_clocks(monkeypatch)
    _seed_judgment_target(db)
    _seed_judgment(db, JUDGMENT_CODE, policy="配当", note="メモ",
                   funding_target=False, judgment_on=SENTINEL_DATE)
    db.commit()
    r = client.put(f"/api/v1/stock-judgments/{JUDGMENT_CODE}",
                   json={"funding_target": True})
    assert r.status_code == 200, r.status_code
    assert r.json()["judgment_on"] == FROZEN_DATE.isoformat()


def _candidate_judgment_updated_on(db, code):
    row = db.execute(
        "SELECT judgment_updated_on FROM stock_judgments WHERE code = %s",
        (code,),
    ).fetchone()
    return row["judgment_updated_on"]


def test_candidate_save_via_api_reflected_and_date_set(client, db,
                                                       monkeypatch):
    _freeze_judgment_clocks(monkeypatch)
    _seed_candidate_only_stock(db)
    db.execute(
        "UPDATE stock_judgments SET judgment_updated_on = %s WHERE code = %s",
        (SENTINEL_DATE, CANDIDATE_ONLY_CODE),
    )
    db.commit()
    r = client.put(f"/api/v1/candidates/{CANDIDATE_ONLY_CODE}",
                   json={"memo": "変えた候補メモ"})
    assert r.status_code == 200, r.status_code
    assert _candidate_judgment_updated_on(db, CANDIDATE_ONLY_CODE) \
        == FROZEN_DATE
    page = _get_page(client, db, CANDIDATE_ONLY_CODE)
    section = _section(page, "判断")
    text = _text(section)
    assert "変えた候補メモ" in text
    assert _has_date(text, FROZEN_DATE.isoformat())


def test_candidate_no_change_keeps_judgment_updated_on(client, db,
                                                       monkeypatch):
    _freeze_judgment_clocks(monkeypatch)
    _seed_candidate_only_stock(db)
    db.execute(
        "UPDATE stock_judgments SET judgment_updated_on = %s WHERE code = %s",
        (SENTINEL_DATE, CANDIDATE_ONLY_CODE),
    )
    db.commit()
    # 値が同じ保存（希望購入価格は 1800.0 と 1800 の型違い同値を含む）
    r = client.put(f"/api/v1/candidates/{CANDIDATE_ONLY_CODE}", json={
        "policy": "配当", "memo": "候補メモ", "target_price": 1800.0,
        "priority": "A",
    })
    assert r.status_code == 200, r.status_code
    assert _candidate_judgment_updated_on(db, CANDIDATE_ONLY_CODE) \
        == SENTINEL_DATE


def test_candidate_priority_change_updates_date(client, db, monkeypatch):
    _freeze_judgment_clocks(monkeypatch)
    _seed_candidate_only_stock(db)
    db.execute(
        "UPDATE stock_judgments SET judgment_updated_on = %s WHERE code = %s",
        (SENTINEL_DATE, CANDIDATE_ONLY_CODE),
    )
    db.commit()
    r = client.put(f"/api/v1/candidates/{CANDIDATE_ONLY_CODE}",
                   json={"priority": "C"})
    assert r.status_code == 200, r.status_code
    assert _candidate_judgment_updated_on(db, CANDIDATE_ONLY_CODE) \
        == FROZEN_DATE


# ------------------------------------------------------------ レビュー回帰
# PR #347 レビュー要対応1〜3の再現テスト（恒常化）。

def test_op_buttons_are_enabled_and_form_submit_wired(client, db):
    """操作ボタンは有効で、フォーム送信は実行に配線されている。

    PR #347 時点では無効化＋送信抑止だったが、実動作の実装で
    有効化され、送信は画面遷移せず（preventDefault）既存 API
    （訂正の corrections／実績合わせの align）への fetch につながる。
    """
    _seed_held_stock(db)
    page = _get_page(client, db, HELD_CODE)
    buttons = re.findall(r"<button[^>]*>(訂正する|合わせる)</button>", page)
    assert buttons == ["訂正する", "合わせる"], buttons
    for m in re.finditer(r"<button([^>]*)>(訂正する|合わせる)</button>", page):
        assert "disabled" not in m.group(1), m.group(0)
    assert "stock-op-form" in page
    assert re.search(r"stock-op-form.*preventDefault|preventDefault.*stock-op-form",
                     page, re.S), "操作フォームの submit ハンドラが無い"
    assert "correction" in page and "align" in page


def test_history_long_memos_use_memo_tip(client, db):
    """要対応-2: 長い買い契機・買いメモ・売りメモは memo_tip で出す。"""
    _seed_held_stock(db)
    long_trigger = "あ" * 30
    long_note = "い" * 30
    long_memo = "う" * 30
    db.execute(
        "INSERT INTO buy_lots(code, name, avg_price, shares,"
        " trigger_note, note, status,"
        " account_type, broker, order_start_date, executed_date,"
        " executed_shares) VALUES (%s, '詳細テスト銘柄', 900, 100,"
        " %s, %s, '約定済', '特定',"
        " %s, '2026-01-05', '2026-01-06', 100)",
        (HELD_CODE, long_trigger, long_note, BROKER_A),
    )
    db.execute(
        "INSERT INTO sales(code, name, buy_price, sell_price,"
        " sell_shares, executed_shares, order_start_date, executed_date,"
        " profit, status, memo, account_type, broker)"
        " VALUES (%s, '詳細テスト銘柄', 800, 1050, 20, 20,"
        " '2026-03-02', '2026-03-03', 5000, '約定済', %s,"
        " '特定', %s)",
        (HELD_CODE, long_memo, BROKER_A),
    )
    db.commit()
    page = _get_page(client, db, HELD_CODE)
    for full in (long_trigger, long_note, long_memo):
        assert f'data-tip="{full}"' in page, "memo_tip (data-tip全文) で出ていない"
        assert f"{full[:20]}…" in page, "先頭20字＋…に省略されていない"


def test_candidate_target_price_shown_only_in_input(client, db):
    """要対応-3: 希望購入価格は入力欄の値としてのみ表示する。"""
    _seed_candidate_only_stock(db)
    page = _get_page(client, db, CANDIDATE_ONLY_CODE)
    section = _section(page, "判断")
    assert not re.search(r"1,800円\s*<input", section), \
        "希望購入価格が入力欄の前に静的表示で重複している"
    assert re.search(r'name="c_target_price" value="1800"', section), \
        "希望購入価格が入力欄の値に出ていない"
