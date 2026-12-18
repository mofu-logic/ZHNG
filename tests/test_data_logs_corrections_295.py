"""Issue #295 決定34・35・38: データ更新画面とログ画面の是正。

仕様（画面仕様 docs/screens/data-update.md・logs.md が正本）:

A. データ更新画面「最新の取得値」の表
- 列構成は 銘柄コード／銘柄名／現在値／1株配当（会社予想）／配当予想の開示日／配当利回り／取得日時。
- 1株配当と配当利回りは、その銘柄の直近の daily_snapshots 行の
  取得値（dividend_forecast と dividend_yield）を使う。配当利回りは
  %単位の値で pctv フィルタの表示（例: 3.53%）に合わせる。
  スナップショットが無い・値が無い銘柄は両列とも「―」。
- 表にサーバ側ソートを付ける。方式は既存画面と同じ共通の型:
  th.sortable＋data-sort キー、見出しクリックで行フラグメントを
  再取得して差し替える。ソート対象は全6列。行フラグメントの
  エンドポイントは既存の命名規則（/master/rows、/logs/rows 等）に
  倣い /data/rows とする。既定の並びは銘柄コード順。
  ソートキーの名前自体は実装の裁量なので、このテストでは画面の
  見出し（th.sortable の data-sort）からキーを読み取って使う。

B. ログ画面
- 表に ID カラムを追加する（先頭の列。app_logs の id を表示）。
- レベルの色: ERROR は赤（neg クラス）、WARNING は amber
  （attention クラス）。
- WARN／WARNING の正の値は「WARNING」に統一する:
  emit_event(severity="WARNING") で DB の severity が "WARNING"
  （severity_number 13）になり、標準出力JSONの severity_text も
  "WARNING" になる。標準ライブラリ経由（OtelBridgeHandler）でも
  同じ。"WARN" を渡しても別名として "WARNING" に寄せられる。
  既に "WARN" で保存されている過去行も、表示では "WARNING" と
  表示され amber になる。
- 詳細列は既存マクロ memo_tip（20字超で省略＋ホバー全文）で表示する。
"""
import json
import re

from app.observability import emit_event

# ------------------------------------------------------------ 汎用ヘルパ

_TAG_RE = re.compile(r"<[^>]+>")


def _cells(row_html):
    """<tr> の HTML からセル文字列（タグ除去・前後空白除去）の列を返す。"""
    return [
        _TAG_RE.sub("", c).strip()
        for c in re.findall(r"<td[^>]*>(.*?)</td>", row_html, re.S)
    ]


def _rows_by_code(html):
    """銘柄コードをキーに、行のセル列を返す（コードは行の先頭セル）。"""
    out = {}
    for row in re.findall(r"<tr[^>]*>(.*?)</tr>", html, re.S):
        cells = _cells(row)
        if cells and re.fullmatch(r"\d{4}", cells[0]):
            out[cells[0]] = cells
    return out


def _code_order(html):
    return [
        cells[0]
        for cells in (
            _cells(r) for r in re.findall(r"<tr[^>]*>(.*?)</tr>", html, re.S)
        )
        if cells and re.fullmatch(r"\d{4}", cells[0])
    ]


def _header_keys(html):
    """見出しラベル -> data-sort キー（sortable な見出しだけ）。"""
    keys = {}
    for attrs, label in re.findall(r"<th(?=[\s>])([^>]*)>(.*?)</th>", html, re.S):
        label = _TAG_RE.sub("", label).strip()
        m = re.search(r'data-sort="([^"]+)"', attrs)
        if "sortable" in attrs and m:
            keys[label] = m.group(1)
    return keys


# ------------------------------------------------- A. データ更新のシード

# code, name, price, captured_at, snapshots[(snap_date, dividend, yield)]
_DATA_SEED = [
    ("4001", "ガンマ", 3000, "2026-11-20 10:00:00+09",
     [("2026-11-24", 999, "99.99"), ("2026-11-25", 50, "1.67")]),
    ("4002", "アルファ", 1000, "2026-11-22 10:00:00+09",
     [("2026-11-25", 35, "3.53")]),
    ("4003", "ベータ", 2000, "2026-11-21 10:00:00+09",
     [("2026-11-25", 80, "4.00")]),
    ("4004", "デルタ", 1500, "2026-11-23 10:00:00+09", []),
    ("4005", "イプシロン", 2500, "2026-11-19 10:00:00+09",
     [("2026-11-25", None, None)]),
]


def _seed_data(db):
    for code, name, price, captured, snaps in _DATA_SEED:
        db.execute(
            "INSERT INTO stocks(code, name, market) VALUES (%s, %s, '東証')",
            (code, name),
        )
        db.execute(
            "INSERT INTO price_points(code, captured_at, price)"
            " VALUES (%s, %s, %s)",
            (code, captured, price),
        )
        for snap_date, dividend, yld in snaps:
            db.execute(
                "INSERT INTO daily_snapshots(code, snap_date, close_price,"
                " dividend_forecast, dividend_yield)"
                " VALUES (%s, %s, %s, %s, %s)",
                (code, snap_date, price, dividend, yld),
            )
    db.commit()


def _data_rows_fragment(client, db, **params):
    r = client.get("/data/rows", params=params)
    assert r.status_code == 200, (
        f"/data/rows がありません（status={r.status_code}）: {r.text[:200]}"
    )
    return r.text


def _sort_key(client, label):
    """画面の見出しから、その列の data-sort キーを読み取る。"""
    r = client.get("/data")
    assert r.status_code == 200
    keys = _header_keys(r.text)
    assert label in keys, (
        f"「{label}」の見出しが th.sortable＋data-sort になっていません"
        f"（sortable な見出し: {sorted(keys)}）"
    )
    return keys[label]


# ------------------------------------------------- A. 最新の取得値の列

def test_data_page_latest_table_has_dividend_columns(client, db):
    _seed_data(db)
    r = client.get("/data")
    assert r.status_code == 200
    rows = _rows_by_code(r.text)
    assert set(rows) == {"4001", "4002", "4003", "4004", "4005"}, rows.keys()
    for code, cells in rows.items():
        assert len(cells) == 7, (
            f"{code} の列数が7ではありません（コード／銘柄名／現在値／"
            f"1株配当（会社予想）／配当予想の開示日／配当利回り／取得日時のはず）: {cells}"
        )
    # 見出しに2列が増えていること。
    assert "1株配当（会社予想）" in r.text and "配当予想の開示日" in r.text and "配当利回り" in r.text


def test_data_page_dividend_values_come_from_latest_snapshot(client, db):
    _seed_data(db)
    rows = _rows_by_code(client.get("/data").text)
    # 直近（2026-11-25）のスナップショットの値。前日の 999／99.99% でない。
    assert rows["4001"][3] == "50", rows["4001"]
    assert rows["4001"][5] == "1.67%", rows["4001"]
    # pctv 表示（%単位の値をそのまま % 付きで）: 3.53 -> 3.53%
    assert rows["4002"][3] == "35", rows["4002"]
    assert rows["4002"][5] == "3.53%", rows["4002"]
    assert rows["4003"][3] == "80", rows["4003"]
    assert rows["4003"][5] == "4.00%", rows["4003"]


def test_data_page_dividend_blank_without_snapshot_value(client, db):
    _seed_data(db)
    rows = _rows_by_code(client.get("/data").text)
    # スナップショット自体が無い銘柄。
    assert rows["4004"][3] == "―", rows["4004"]
    assert rows["4004"][5] == "―", rows["4004"]
    # スナップショットはあるが配当・利回りの値が無い銘柄。
    assert rows["4005"][3] == "―", rows["4005"]
    assert rows["4005"][5] == "―", rows["4005"]


def test_data_page_default_order_is_code_ascending(client, db):
    _seed_data(db)
    assert _code_order(client.get("/data").text) == [
        "4001", "4002", "4003", "4004", "4005",
    ]


def test_data_page_all_seven_headers_are_sortable(client, db):
    _seed_data(db)
    r = client.get("/data")
    keys = _header_keys(r.text)
    for label in ("銘柄コード", "銘柄名", "現在値", "1株配当（会社予想）",
                  "配当予想の開示日", "配当利回り",
                  "取得日時"):
        assert label in keys, (
            f"「{label}」が th.sortable＋data-sort になっていません"
            f"（sortable な見出し: {sorted(keys)}）"
        )


# ------------------------------------------------- A. 行フラグメントのソート

def test_data_rows_fragment_default_order(client, db):
    _seed_data(db)
    frag = _data_rows_fragment(client, db)
    assert _code_order(frag) == ["4001", "4002", "4003", "4004", "4005"]
    rows = _rows_by_code(frag)
    assert rows["4002"][3] == "35" and rows["4002"][5] == "3.53%"


def test_data_rows_sort_code(client, db):
    _seed_data(db)
    key = _sort_key(client, "銘柄コード")
    asc = _data_rows_fragment(client, db, sort=key, dir="asc")
    assert _code_order(asc) == ["4001", "4002", "4003", "4004", "4005"]
    desc = _data_rows_fragment(client, db, sort=key, dir="desc")
    assert _code_order(desc) == ["4005", "4004", "4003", "4002", "4001"]


def test_data_rows_sort_name(client, db):
    _seed_data(db)
    key = _sort_key(client, "銘柄名")
    # C照合（コードポイント順）: アルファ < イプシロン < ガンマ < デルタ < ベータ
    asc = _data_rows_fragment(client, db, sort=key, dir="asc")
    assert _code_order(asc) == ["4002", "4005", "4001", "4004", "4003"]
    desc = _data_rows_fragment(client, db, sort=key, dir="desc")
    assert _code_order(desc) == ["4003", "4004", "4001", "4005", "4002"]


def test_data_rows_sort_price(client, db):
    _seed_data(db)
    key = _sort_key(client, "現在値")
    asc = _data_rows_fragment(client, db, sort=key, dir="asc")
    assert _code_order(asc) == ["4002", "4004", "4003", "4005", "4001"]
    desc = _data_rows_fragment(client, db, sort=key, dir="desc")
    assert _code_order(desc) == ["4001", "4005", "4003", "4004", "4002"]


def test_data_rows_sort_captured_at(client, db):
    _seed_data(db)
    key = _sort_key(client, "取得日時")
    asc = _data_rows_fragment(client, db, sort=key, dir="asc")
    assert _code_order(asc) == ["4005", "4001", "4003", "4002", "4004"]
    desc = _data_rows_fragment(client, db, sort=key, dir="desc")
    assert _code_order(desc) == ["4004", "4002", "4003", "4001", "4005"]


def _valued_subsequence(html):
    """配当の値がある銘柄だけを、表示順のまま取り出す。"""
    rows = _rows_by_code(html)
    return [c for c in _code_order(html) if rows[c][3] != "―"]


def test_data_rows_sort_dividend(client, db):
    _seed_data(db)
    key = _sort_key(client, "1株配当（会社予想）")
    # 値のある銘柄同士の順序（35 < 50 < 80）。値の無い銘柄の置き場所
    # （0扱いか NULL 扱いか）は実装の裁量とし、ここでは固定しない。
    asc = _data_rows_fragment(client, db, sort=key, dir="asc")
    assert _valued_subsequence(asc) == ["4002", "4001", "4003"]
    assert sorted(_code_order(asc)) == [
        "4001", "4002", "4003", "4004", "4005"]
    desc = _data_rows_fragment(client, db, sort=key, dir="desc")
    assert _valued_subsequence(desc) == ["4003", "4001", "4002"]


def test_data_rows_sort_dividend_yield(client, db):
    _seed_data(db)
    key = _sort_key(client, "配当利回り")
    # 値のある銘柄同士の順序（1.67 < 3.53 < 4.00）。
    asc = _data_rows_fragment(client, db, sort=key, dir="asc")
    assert _valued_subsequence(asc) == ["4001", "4002", "4003"]
    desc = _data_rows_fragment(client, db, sort=key, dir="desc")
    assert _valued_subsequence(desc) == ["4003", "4002", "4001"]


# ------------------------------------------------- B. WARNING への統一

def _log_rows(db, body):
    return db.execute(
        "SELECT * FROM app_logs WHERE body = %s", (body,)
    ).fetchall()


def _stdout_records(capsys, body):
    return [
        json.loads(line)
        for line in capsys.readouterr().out.splitlines()
        if f'"{body}"' in line
    ]


def test_emit_event_warning_is_canonical_in_db_and_stdout(db, capsys):
    emit_event("test295.warning", severity="WARNING")
    rows = _log_rows(db, "test295.warning")
    assert len(rows) == 1
    assert rows[0]["severity"] == "WARNING", rows[0]["severity"]
    assert rows[0]["severity_number"] == 13
    recs = _stdout_records(capsys, "test295.warning")
    assert len(recs) == 1
    assert recs[0]["severity_text"] == "WARNING", recs[0]["severity_text"]
    assert recs[0]["severity_number"] == 13


def test_emit_event_warn_alias_is_accepted_as_warning(db, capsys):
    emit_event("test295.warn_alias", severity="WARN")
    rows = _log_rows(db, "test295.warn_alias")
    assert len(rows) == 1
    assert rows[0]["severity"] == "WARNING", rows[0]["severity"]
    assert rows[0]["severity_number"] == 13
    recs = _stdout_records(capsys, "test295.warn_alias")
    assert len(recs) == 1
    assert recs[0]["severity_text"] == "WARNING", recs[0]["severity_text"]


def test_bridge_handler_warning_uses_warning_text(db, capsys):
    import logging as py_logging

    from app.observability import OtelBridgeHandler

    handler = OtelBridgeHandler()
    record = py_logging.LogRecord(
        name="stock-app", level=py_logging.WARNING, pathname=__file__,
        lineno=1, msg="bridge warn 295", args=(), exc_info=None,
    )
    handler.emit(record)
    rows = _log_rows(db, "bridge warn 295")
    assert len(rows) == 1
    assert rows[0]["severity"] == "WARNING", rows[0]["severity"]
    assert rows[0]["severity_number"] == 13
    recs = _stdout_records(capsys, "bridge warn 295")
    assert len(recs) == 1
    assert recs[0]["severity_text"] == "WARNING", recs[0]["severity_text"]


# ------------------------------------------------- B. ログ画面の表示

_LONG_ATTRS = {"detail": "abcdefghijklmnopqrstuvwxyz0123456789"}
_LONG_ATTRS_TEXT = "detail=abcdefghijklmnopqrstuvwxyz0123456789"


def _seed_logs(db):
    db.execute(
        "INSERT INTO app_logs(ts, severity, severity_number, body, attributes)"
        " VALUES (now(), 'ERROR', 17, 'e295.error_event',"
        " '{\"code\": \"9999\"}'::jsonb)"
    )
    db.execute(
        "INSERT INTO app_logs(ts, severity, severity_number, body, attributes)"
        " VALUES (now(), 'WARN', 13, 'e295.legacy_warn_event', %s::jsonb)",
        (json.dumps(_LONG_ATTRS),),
    )
    db.execute(
        "INSERT INTO app_logs(ts, severity, severity_number, body, attributes)"
        " VALUES (now(), 'WARNING', 13, 'e295.warning_event', '{}'::jsonb)"
    )
    db.commit()


def _log_id(db, body):
    row = db.execute(
        "SELECT id FROM app_logs WHERE body = %s", (body,)
    ).fetchone()
    assert row is not None
    return row["id"]


def _row_html(html, body):
    for row in re.findall(r"<tr[^>]*>(.*?)</tr>", html, re.S):
        if body in row:
            return row
    raise AssertionError(f"{body} の行がありません: {html[:400]}")


def _level_cell(row_html):
    """レベル列の (表示文字列, class 属性) を返す。列順は ID／日時／レベル／…。"""
    tds = re.findall(r"<td([^>]*)>(.*?)</td>", row_html, re.S)
    assert len(tds) >= 5, f"ログ行の列が足りません（ID列を含む5列のはず）: {tds}"
    attrs, inner = tds[2]
    m = re.search(r'class="([^"]*)"', attrs)
    return _TAG_RE.sub("", inner).strip(), (m.group(1) if m else "")


def _assert_log_table(html, db):
    # 先頭列が ID で、その行の app_logs.id が表示されること。
    for body in ("e295.error_event", "e295.legacy_warn_event",
                 "e295.warning_event"):
        row = _row_html(html, body)
        cells = _cells(row)
        assert cells[0] == str(_log_id(db, body)), (
            f"{body} の先頭セルが id ではありません: {cells}"
        )
    # ERROR は neg（赤）、WARNING は attention（amber）。
    text, cls = _level_cell(_row_html(html, "e295.error_event"))
    assert text == "ERROR" and "neg" in cls.split(), (text, cls)
    assert "attention" not in cls.split(), (text, cls)
    text, cls = _level_cell(_row_html(html, "e295.warning_event"))
    assert text == "WARNING" and "attention" in cls.split(), (text, cls)
    assert "neg" not in cls.split(), (text, cls)
    # 過去の "WARN" 行も表示では "WARNING" に寄り、amber になる。
    text, cls = _level_cell(_row_html(html, "e295.legacy_warn_event"))
    assert text == "WARNING", text
    assert "attention" in cls.split(), (text, cls)
    assert "neg" not in cls.split(), (text, cls)


def test_logs_page_has_id_column_and_level_colors(client, db):
    _seed_logs(db)
    r = client.get("/logs")
    assert r.status_code == 200
    heads = [
        _TAG_RE.sub("", h).strip()
        for h in re.findall(r"<th(?=[\s>])[^>]*>(.*?)</th>", r.text, re.S)
    ]
    assert heads[:5] == ["ID", "日時", "レベル", "イベント", "詳細"], heads
    _assert_log_table(r.text, db)


def test_logs_rows_fragment_has_id_column_and_level_colors(client, db):
    _seed_logs(db)
    r = client.get("/logs/rows")
    assert r.status_code == 200
    _assert_log_table(r.text, db)


def test_logs_detail_uses_memo_tip_with_truncation(client, db):
    _seed_logs(db)
    for url in ("/logs", "/logs/rows"):
        r = client.get(url)
        assert r.status_code == 200
        row = _row_html(r.text, "e295.legacy_warn_event")
        m = re.search(
            r'<span class="memo-tip" data-tip="([^"]*)">([^<]*)</span>', row)
        assert m, f"{url}: 詳細が memo-tip の span で出ていません: {row}"
        # data-tip に全文、表示は先頭20字＋「…」。
        assert m.group(1) == _LONG_ATTRS_TEXT, m.group(1)
        assert m.group(2) == _LONG_ATTRS_TEXT[:20] + "…", m.group(2)
