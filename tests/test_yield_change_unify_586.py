"""Issue #586: 前日比と配当利回り・優待込み利回りの計算を全画面で揃える。

合意した仕様:
1. 前日比は現在値（current_prices＝終値のある直近行）と、その銘柄の
   最新スナップショット行の prev_close で計算する。サマリーの値動きは
   全銘柄共通の最新2日付の行同士の比較をやめ、市場ごとに取り込み日が
   ずれていても保有銘柄が値動きから落ちない。prev_close が調整済み
   （分割等）の場合はその値を使う。
2. 配当利回りは保存された dividend_yield に依存せず、最新開示の
   1株配当÷現在値で表示・ソートする（データ更新画面を含む）。
3. 配当予想が無い銘柄の配当利回りは 0.00% ではなく空欄（―）とし、
   平均利回りの計算からも除外する。優待込み利回りも、配当も優待も
   無ければ空欄とする（優待だけある場合は 4 のとおり表示する）。
   配当予想が0円の銘柄は 0.00% とする。保有一覧・マスタ・銘柄詳細・
   候補・AI文脈で揃える。
4. 優待込み利回りの前提株数は保有合計株数（保有が無ければ100株）と
   し、保有一覧の行ごと（複数口座行で優待全額を各行に付ける形）・
   マスタの常時100株仮定をやめて、銘柄詳細・AI文脈と同じ前提に
   揃える。配当が無く優待だけの銘柄でも優待込み利回りを表示する
   （配当0として計算）。
"""
import re

from conftest import seed_settings

_TAG_RE = re.compile(r"<[^>]+>")


# ------------------------------------------------------------ シード

def _stock(db, code, name=None, market="東証"):
    db.execute(
        "INSERT INTO stocks(code, name, market) VALUES (%s, %s, %s)",
        (code, name or f"銘柄{code}", market))


def _holding(db, code, shares, avg_price=1000, account_type="特定"):
    db.execute(
        "INSERT INTO holdings(code, account_type, avg_price, shares)"
        " VALUES (%s, %s, %s, %s)",
        (code, account_type, avg_price, shares))


def _snap(db, code, snap_date, close=None, prev_close=None,
          dividend=None, disc_date=None, saved_yield=None):
    db.execute(
        "INSERT INTO daily_snapshots(code, snap_date, close_price,"
        " prev_close, dividend_forecast, dividend_disc_date,"
        " dividend_yield) VALUES (%s, %s, %s, %s, %s, %s, %s)",
        (code, snap_date, close, prev_close, dividend, disc_date,
         saved_yield))


def _benefit(db, code, value):
    db.execute(
        "INSERT INTO benefits(code, benefit_status, benefit_value)"
        " VALUES (%s, %s, %s)"
        " ON CONFLICT(code) DO UPDATE SET"
        " benefit_status = EXCLUDED.benefit_status,"
        " benefit_value = EXCLUDED.benefit_value",
        (code, "あり" if value else "未設定", value))


def _master(db, code):
    # マスタ一覧は優待「あり」で引く（#614）。
    db.execute(
        "INSERT INTO benefits(code, benefit_status)"
        " VALUES (%s, 'あり')"
        " ON CONFLICT(code) DO NOTHING", (code,))


def _candidate(db, code):
    db.execute("INSERT INTO candidates(code) VALUES (%s)", (code,))


# ------------------------------------------------------------ HTML解析

def _cells(row_html):
    return [
        _TAG_RE.sub("", c).strip()
        for c in re.findall(r"<td[^>]*>(.*?)</td>", row_html, re.S)
    ]


def _num_cells(row_html):
    return [
        _TAG_RE.sub("", c).strip()
        for c in re.findall(
            r'<td class="num[^"]*"[^>]*>(.*?)</td>', row_html, re.S)
    ]


def _rows(html):
    """(セル列, 数値セル列) の一覧。先頭セルが銘柄コードの行だけ。"""
    out = []
    for row in re.findall(r"<tr[^>]*>(.*?)</tr>", html, re.S):
        cells = _cells(row)
        if cells and re.fullmatch(r"\d{4}", cells[0]):
            out.append((cells, _num_cells(row)))
    return out


def _row(html, code):
    for cells, nums in _rows(html):
        if cells[0] == code:
            return cells, nums
    raise AssertionError(f"{code} の行がありません")


def _code_order(html):
    return [cells[0] for cells, _nums in _rows(html)]


def _kpi_value(body, label):
    idx = body.find(label)
    assert idx != -1, f"KPI ラベルが見つかりません: {label}"
    start = body.find('<div class="v">', idx)
    assert start != -1, f"KPI の値が見つかりません: {label}"
    end = body.find("</div>", start)
    return body[start + len('<div class="v">'):end].strip()


def _section(body, start_label, end_label):
    start = body.find(start_label)
    assert start != -1, f"節が見つかりません: {start_label}"
    end = body.find(end_label, start)
    assert end != -1, f"節の終わりが見つかりません: {end_label}"
    return body[start:end]


# 保有一覧の数値セル順: 現在値, 平均取得単価, 株数, 評価額, 損益,
# 損益率, 利回り（買値）, 利回り（現在値）, 年間配当予想, 優待体感額,
# 優待込み（現在値）
_Y_BUY, _Y_NOW, _YB_NOW = 6, 7, 10


# ------------------------------------------------- 1. サマリーの値動き

def test_summary_movers_staggered_market_and_adjusted_prev_close(
        client, db):
    """取り込み日がずれた保有銘柄も値動きに残り、調整済み prev_close
    を使う。

    1111（東証）は12/18まで取り込み済みで、分割調整済みの
    prev_close=1,000 に対して終値1,050（+5.00%）。前日行の終値
    2,000 と比べた -47.50% ではない。
    2222（名証）は12/17分までしか取り込まれていないが、現在値990と
    最新行の prev_close=900 で +10.00% として値動きに残る。
    3333 は最新行の prev_close が無いため値動きに入らない
    （前日行の終値で代用しない）。
    """
    _stock(db, "1111")
    _holding(db, "1111", 100)
    _snap(db, "1111", "2026-12-17", close=2000, prev_close=1900)
    _snap(db, "1111", "2026-12-18", close=1050, prev_close=1000)
    _stock(db, "2222", market="名証")
    _holding(db, "2222", 100)
    _snap(db, "2222", "2026-12-16", close=900, prev_close=850)
    _snap(db, "2222", "2026-12-17", close=990, prev_close=900)
    _stock(db, "3333")
    _holding(db, "3333", 100)
    _snap(db, "3333", "2026-12-17", close=400, prev_close=390)
    _snap(db, "3333", "2026-12-18", close=500, prev_close=None)
    db.commit()

    body = client.get("/summary").text
    movers = _section(body, "値動きの大きかった銘柄", "配当予想の変化")
    # 騰落率の大きい順に 2222 → 1111。3333 は入らない。
    assert _code_order(movers) == ["2222", "1111"]
    cells, _nums = _row(movers, "2222")
    assert cells[2] == "900"   # 最新行の prev_close
    assert cells[3] == "990"   # 現在値（終値のある直近行）
    assert cells[4] == "+10.00%"
    cells, _nums = _row(movers, "1111")
    assert cells[2] == "1,000"  # 調整済み prev_close
    assert cells[3] == "1,050"
    assert cells[4] == "+5.00%"
    # 騰落数も同じ母集団で数える。
    assert "値上がり銘柄数：2銘柄" in body
    assert "値下がり銘柄数：0銘柄" in body
    assert "変わらず銘柄数：0銘柄" in body


def test_summary_movers_latest_row_without_close(client, db):
    """最新行に終値が無くても、現在値（直近の終値）と最新行の
    prev_close で値動きに入る（売買なしの日は変わらず）。"""
    _stock(db, "1111")
    _holding(db, "1111", 100)
    _snap(db, "1111", "2026-12-17", close=1000, prev_close=950)
    _snap(db, "1111", "2026-12-18", close=None, prev_close=1000)
    _stock(db, "2222")
    _holding(db, "2222", 100)
    _snap(db, "2222", "2026-12-18", close=1100, prev_close=1000)
    db.commit()

    body = client.get("/summary").text
    movers = _section(body, "値動きの大きかった銘柄", "配当予想の変化")
    assert _code_order(movers) == ["2222", "1111"]
    cells, _nums = _row(movers, "1111")
    assert cells[2] == "1,000"
    assert cells[3] == "1,000"
    assert cells[4] == "0.00%"
    assert "値上がり銘柄数：1銘柄" in body
    assert "変わらず銘柄数：1銘柄" in body


def test_summary_dividend_change_yield_uses_current_price(client, db):
    """配当予想の変化の利回りも、取り込み日がずれた銘柄で現在値
    （終値のある直近行）を使って都度計算する。"""
    _stock(db, "1111")
    _holding(db, "1111", 100)
    _snap(db, "1111", "2026-12-18", close=2000, prev_close=1900)
    _stock(db, "2222", market="名証")
    _holding(db, "2222", 100)
    _snap(db, "2222", "2026-12-17", close=1000, prev_close=950)
    run_id = db.execute(
        "INSERT INTO fetch_runs(started_at, finished_at, ok_count,"
        " ng_count, note, total_count, done_count)"
        " VALUES (now(), now(), 2, 0, 'batch', 2, 2) RETURNING id"
    ).fetchone()["id"]
    db.execute(
        "INSERT INTO dividend_changes(run_id, code, old_div, new_div)"
        " VALUES (%s, '2222', 40, 50)", (run_id,))
    db.commit()

    body = client.get("/summary").text
    changes = _section(body, "配当予想の変化", "保有株のニュース")
    cells, _nums = _row(changes, "2222")
    assert cells[3] == "4.00% → 5.00%"


def test_detail_candidate_ai_change_uses_adjusted_prev_close(client, db):
    """銘柄詳細・購入候補・AI文脈の前日比は、調整済み prev_close と
    現在値で計算する（既に揃っている箇所の回帰固定）。"""
    _stock(db, "1111")
    _holding(db, "1111", 100)
    _candidate(db, "1111")
    _snap(db, "1111", "2026-12-17", close=2000, prev_close=1900)
    _snap(db, "1111", "2026-12-18", close=1050, prev_close=1000)
    db.commit()

    detail = client.get("/stocks/1111").text
    assert "前日比" in detail
    assert "+5.00%" in detail
    assert "-47.50%" not in detail

    candidates = client.get("/candidates").text
    _cells_out, nums = _row(candidates, "1111")
    # 数値セル順: 現在値, 前日比, 1株配当, 配当利回り, ...
    assert nums[0] == "1,050"
    assert nums[1] == "+50（+5.00%）"

    from app.core.ai_context import build_context
    ctx = build_context(db, "1111")
    assert "前日終値: 1,000円" in ctx
    assert "前日比: 50円（5.00%）" in ctx


# ------------------------------------------------- 2. データ更新の利回り

def test_data_yield_computed_not_saved(client, db):
    """データ更新画面の配当利回りは保存値ではなく、最新開示の
    1株配当÷現在値で都度計算する。配当0円は0.00%、配当予想が無い
    銘柄と現在値が無い銘柄は空欄（―）。"""
    _stock(db, "1111")
    _snap(db, "1111", "2026-12-18", close=1000, dividend=50,
          disc_date="2026-09-01", saved_yield=9.99)
    _stock(db, "2222")
    _snap(db, "2222", "2026-12-18", close=1000, dividend=0,
          disc_date="2026-09-01", saved_yield=5.00)
    _stock(db, "3333")
    _snap(db, "3333", "2026-12-18", close=1000, dividend=None,
          saved_yield=7.77)
    _stock(db, "4444")
    _snap(db, "4444", "2026-12-18", close=None, dividend=50,
          disc_date="2026-09-01", saved_yield=5.00)
    db.commit()

    body = client.get("/data").text
    # セル順: コード, 銘柄名, 現在値, 1株配当, 開示日, 配当利回り, 取得日時
    assert _row(body, "1111")[0][5] == "5.00%"
    assert _row(body, "2222")[0][5] == "0.00%"
    assert _row(body, "3333")[0][5] == "―"
    assert _row(body, "4444")[0][5] == "―"


def test_data_yield_sort_uses_computed_yield(client, db):
    """データ更新画面の配当利回りソートも都度計算の値で並べる
    （保存値の順とは逆になる並びで確かめる）。"""
    _stock(db, "1111")
    _snap(db, "1111", "2026-12-18", close=1000, dividend=50,
          disc_date="2026-09-01", saved_yield=1.00)   # 都度計算 5.00%
    _stock(db, "2222")
    _snap(db, "2222", "2026-12-18", close=1000, dividend=30,
          disc_date="2026-09-01", saved_yield=9.00)   # 都度計算 3.00%
    _stock(db, "3333")
    _snap(db, "3333", "2026-12-18", close=500, dividend=10,
          disc_date="2026-09-01", saved_yield=0.10)   # 都度計算 2.00%
    db.commit()

    # ソートキーは画面の見出しから読み取る（キー名自体は実装の裁量）。
    page = client.get("/data").text
    key = None
    for attrs, label in re.findall(
            r"<th(?=[\s>])([^>]*)>(.*?)</th>", page, re.S):
        if _TAG_RE.sub("", label).strip() == "配当利回り":
            m = re.search(r'data-sort="([^"]+)"', attrs)
            key = m.group(1) if m else None
    assert key, "配当利回りの見出しがソート可能になっていません"

    desc = client.get(
        "/data/rows", params={"sort": key, "dir": "desc"}).text
    assert _code_order(desc) == ["1111", "2222", "3333"]
    asc = client.get(
        "/data/rows", params={"sort": key, "dir": "asc"}).text
    assert _code_order(asc) == ["3333", "2222", "1111"]


def test_yield_computed_not_saved_on_other_screens(client, db):
    """保有一覧・マスタ・銘柄詳細・候補・AI文脈の配当利回りも
    保存値ではなく都度計算（既に揃っている箇所の回帰固定）。"""
    seed_settings(db)
    _stock(db, "1111")
    _holding(db, "1111", 100)
    _master(db, "1111")
    _candidate(db, "1111")
    _snap(db, "1111", "2026-12-18", close=1000, dividend=50,
          disc_date="2026-09-01", saved_yield=9.99)
    db.commit()

    _cells_out, nums = _row(client.get("/").text, "1111")
    assert nums[_Y_NOW] == "5.00%"
    _cells_out, nums = _row(client.get("/master").text, "1111")
    assert nums[-2] == "5.00%"
    _cells_out, nums = _row(client.get("/candidates").text, "1111")
    assert nums[3] == "5.00%"
    detail = client.get("/stocks/1111").text
    assert re.search(
        r"配当利回り（現在値）</th><td>5\.00%</td>", detail), detail
    from app.core.ai_context import build_context
    assert "配当利回り: 5.00%" in build_context(db, "1111")


# --------------------------------------- 3. 配当なしの扱い（保有一覧）

def test_dashboard_no_dividend_blank_excluded_from_average(client, db):
    """配当予想が無い保有は利回り3列とも空欄で、平均利回りから
    除外する。配当0円の保有は0.00%で平均に含める。"""
    seed_settings(db)
    _stock(db, "1111")
    _holding(db, "1111", 100, avg_price=500)
    _snap(db, "1111", "2026-12-18", close=1000, dividend=50,
          disc_date="2026-09-01")
    _stock(db, "2222")
    _holding(db, "2222", 100, avg_price=1000)
    _snap(db, "2222", "2026-12-18", close=1000, dividend=None)
    _stock(db, "3333")
    _holding(db, "3333", 100, avg_price=1000)
    _snap(db, "3333", "2026-12-18", close=1000, dividend=0,
          disc_date="2026-09-01")
    db.commit()

    body = client.get("/").text
    _cells_out, nums = _row(body, "2222")
    assert nums[_Y_BUY] == "―"
    assert nums[_Y_NOW] == "―"
    assert nums[_YB_NOW] == "―"
    _cells_out, nums = _row(body, "3333")
    assert nums[_Y_BUY] == "0.00%"
    assert nums[_Y_NOW] == "0.00%"
    assert nums[_YB_NOW] == "0.00%"
    # 平均は 1111（現在値5.00%／買値10.00%）と 3333（0.00%）だけ。
    assert _kpi_value(body, "平均配当利回り（現在値ベース）") == "2.50%"
    assert _kpi_value(body, "平均配当利回り（買値ベース）") == "5.00%"


def test_dashboard_benefit_only_yb_total_shares_premise(client, db):
    """配当が無く優待だけの保有は、配当利回りは空欄のまま
    優待込み利回りを表示し、前提株数は保有合計株数とする
    （複数口座行のどちらにも同じ値が出る）。"""
    seed_settings(db)
    _stock(db, "1111")
    _holding(db, "1111", 100, account_type="特定")
    _holding(db, "1111", 200, account_type="NISA")
    _benefit(db, "1111", 6000)
    _snap(db, "1111", "2026-12-18", close=1000, dividend=None)
    db.commit()

    body = client.get("/").text
    rows = [nums for cells, nums in _rows(body) if cells[0] == "1111"]
    assert len(rows) == 2
    for nums in rows:
        assert nums[_Y_BUY] == "―"
        assert nums[_Y_NOW] == "―"
        # 優待6,000 ÷（現在値1,000 × 保有合計300株）= 2.00%
        assert nums[_YB_NOW] == "2.00%"


# --------------------------------- 4. 優待込み利回りの前提株数（一覧）

def test_dashboard_yb_uses_total_shares_every_row(client, db):
    """複数口座行の優待込み利回りは、行ごとの株数ではなく保有合計
    株数を前提にし、優待全額を各行に付けない。"""
    seed_settings(db)
    _stock(db, "1111")
    _holding(db, "1111", 100, account_type="特定")
    _holding(db, "1111", 200, account_type="NISA")
    _benefit(db, "1111", 6000)
    _snap(db, "1111", "2026-12-18", close=1000, dividend=10,
          disc_date="2026-09-01")
    db.commit()

    body = client.get("/").text
    rows = [nums for cells, nums in _rows(body) if cells[0] == "1111"]
    assert len(rows) == 2
    for nums in rows:
        # (配当10×300 + 優待6,000) ÷ (現在値1,000×300) = 3.00%
        assert nums[_YB_NOW] == "3.00%"


def test_dashboard_yb_sort_and_filter_use_total_shares(client, db):
    """優待込み利回りのソートと利回りフィルタも保有合計株数の
    前提で判定する。"""
    seed_settings(db)
    # 1111: 合計300株（100+200）、前提を揃えると優待込み3.00%。
    # 行ごと計算では7.00%／4.00%になってしまう。
    _stock(db, "1111")
    _holding(db, "1111", 100, account_type="特定")
    _holding(db, "1111", 200, account_type="NISA")
    _benefit(db, "1111", 6000)
    _snap(db, "1111", "2026-12-18", close=1000, dividend=10,
          disc_date="2026-09-01")
    # 2222: 100株のみ、優待込み4.00%。
    _stock(db, "2222")
    _holding(db, "2222", 100)
    _snap(db, "2222", "2026-12-18", close=1000, dividend=40,
          disc_date="2026-09-01")
    db.commit()

    rows = client.get(
        "/holdings/rows", params={"sort": "yb_now", "dir": "desc"}).text
    assert _code_order(rows) == ["2222", "1111", "1111"]
    filtered = client.get(
        "/holdings/rows",
        params={"yield_type": "ybnow", "yield_min": "3.5"}).text
    assert _code_order(filtered) == ["2222"]


# --------------------------------- 3・4. マスタの利回りと前提株数

def test_master_yields_premise_and_no_dividend(client, db):
    """マスタの優待込み利回りは保有合計株数（保有が無ければ100株）
    を前提とし、配当予想が無い銘柄の配当利回りは空欄、優待だけの
    銘柄は優待込みを表示、配当も優待も無ければ両方空欄、配当0円は
    0.00% とする。"""
    # 1111: 保有合計300株 → (10×300+6,000)÷(1,000×300)=3.00%
    _stock(db, "1111")
    _master(db, "1111")
    _holding(db, "1111", 100, account_type="特定")
    _holding(db, "1111", 200, account_type="NISA")
    _benefit(db, "1111", 6000)
    _snap(db, "1111", "2026-12-18", close=1000, dividend=10,
          disc_date="2026-09-01")
    # 2222: 保有なし → 100株前提 (10×100+6,000)÷(1,000×100)=7.00%
    _stock(db, "2222")
    _master(db, "2222")
    _benefit(db, "2222", 6000)
    _snap(db, "2222", "2026-12-18", close=1000, dividend=10,
          disc_date="2026-09-01")
    # 3333: 保有合計300株・優待のみ → 利回り空欄、優待込み2.00%
    _stock(db, "3333")
    _master(db, "3333")
    _holding(db, "3333", 300)
    _benefit(db, "3333", 6000)
    _snap(db, "3333", "2026-12-18", close=1000, dividend=None)
    # 4444: 配当も優待もなし → 両方空欄
    _stock(db, "4444")
    _master(db, "4444")
    _snap(db, "4444", "2026-12-18", close=1000, dividend=None)
    # 5555: 配当0円・保有なし → 0.00%、優待込み6.00%
    _stock(db, "5555")
    _master(db, "5555")
    _benefit(db, "5555", 6000)
    _snap(db, "5555", "2026-12-18", close=1000, dividend=0,
          disc_date="2026-09-01")
    # 6666: 保有50株 → 50株前提 (10×50+3,000)÷(1,000×50)=7.00%
    _stock(db, "6666")
    _master(db, "6666")
    _holding(db, "6666", 50)
    _benefit(db, "6666", 3000)
    _snap(db, "6666", "2026-12-18", close=1000, dividend=10,
          disc_date="2026-09-01")
    db.commit()

    body = client.get("/master").text
    # 数値セルの末尾2列が 利回り（現在値）／優待込み（現在値）。
    expected = {
        "1111": ("1.00%", "3.00%"),
        "2222": ("1.00%", "7.00%"),
        "3333": ("―", "2.00%"),
        "4444": ("―", "―"),
        "5555": ("0.00%", "6.00%"),
        "6666": ("1.00%", "7.00%"),
    }
    for code, yields in expected.items():
        _cells_out, nums = _row(body, code)
        assert tuple(nums[-2:]) == yields, (code, nums)


# --------------------------------- 3・4. 銘柄詳細・候補・AI文脈

def _detail_yields(client, code):
    body = client.get(f"/stocks/{code}").text
    div = re.search(r"配当利回り（現在値）</th><td>([^<]*)</td>", body)
    yb = re.search(r"優待込み利回り（現在値）</th><td>([^<]*)</td>", body)
    assert div and yb, body
    return div.group(1), yb.group(1)


def test_detail_benefit_only_and_no_dividend(client, db):
    """銘柄詳細: 優待だけの銘柄でも優待込み利回りを表示し
    （保有合計株数前提）、配当0円は0.00%、配当も優待も無ければ
    両方空欄とする。"""
    _stock(db, "1111")
    _holding(db, "1111", 100, account_type="特定")
    _holding(db, "1111", 200, account_type="NISA")
    _benefit(db, "1111", 6000)
    _snap(db, "1111", "2026-12-18", close=1000, dividend=None)
    _stock(db, "2222")
    _benefit(db, "2222", 6000)
    _snap(db, "2222", "2026-12-18", close=1000, dividend=0,
          disc_date="2026-09-01")
    _stock(db, "3333")
    _snap(db, "3333", "2026-12-18", close=1000, dividend=None)
    db.commit()

    # 1111: 優待6,000 ÷（1,000×300株）= 2.00%
    assert _detail_yields(client, "1111") == ("―", "2.00%")
    # 2222: 保有なし100株前提、(0×100+6,000)÷(1,000×100)=6.00%
    assert _detail_yields(client, "2222") == ("0.00%", "6.00%")
    assert _detail_yields(client, "3333") == ("―", "―")


def test_candidates_no_dividend_blank_zero_is_zero(client, db):
    """購入候補: 配当予想が無い銘柄の配当利回りは空欄（APIでは
    null）、配当0円は0.00%（APIでは0.0）とする。"""
    _stock(db, "1111")
    _candidate(db, "1111")
    _snap(db, "1111", "2026-12-18", close=1000, dividend=None)
    _stock(db, "2222")
    _candidate(db, "2222")
    _snap(db, "2222", "2026-12-18", close=1000, dividend=0,
          disc_date="2026-09-01")
    db.commit()

    body = client.get("/candidates").text
    # 数値セル順: 現在値, 前日比, 1株配当, 配当利回り, ...
    assert _row(body, "1111")[1][3] == "―"
    assert _row(body, "2222")[1][3] == "0.00%"
    api = {r["code"]: r for r in client.get("/api/v1/candidates").json()}
    assert api["1111"]["dividend_yield"] is None
    assert api["2222"]["dividend_yield"] == 0.0


def test_ai_context_benefit_only_and_no_dividend(db):
    """AI文脈: 優待だけの銘柄は配当利回りの行を出さず優待込み
    利回りを表示し（保有合計株数前提）、配当0円は0.00%、配当も
    優待も無ければどちらの行も出さない。"""
    _stock(db, "1111")
    _holding(db, "1111", 100, account_type="特定")
    _holding(db, "1111", 200, account_type="NISA")
    _benefit(db, "1111", 6000)
    _snap(db, "1111", "2026-12-18", close=1000, dividend=None)
    _stock(db, "2222")
    _benefit(db, "2222", 6000)
    _snap(db, "2222", "2026-12-18", close=1000, dividend=0,
          disc_date="2026-09-01")
    _stock(db, "3333")
    _snap(db, "3333", "2026-12-18", close=1000, dividend=None)
    db.commit()

    from app.core.ai_context import build_context
    ctx = build_context(db, "1111")
    assert "配当利回り:" not in ctx
    assert "優待込み利回り: 2.00%" in ctx
    ctx = build_context(db, "2222")
    assert "配当利回り: 0.00%" in ctx
    assert "優待込み利回り: 6.00%" in ctx
    ctx = build_context(db, "3333")
    assert "配当利回り:" not in ctx
    assert "優待込み利回り:" not in ctx
