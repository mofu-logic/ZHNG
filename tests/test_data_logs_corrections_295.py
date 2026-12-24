"""Issue #295 決定34・35・38: データ更新画面とログ画面の是正。

仕様（画面仕様 docs/screens/data-update.md・logs.md が正本）:

A. データ更新画面「最新の取得値」の表は Issue #640 で廃止され、
   データ取得結果の表に作り替えられた（対象テストは
   tests/test_data_results_640.py）。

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
            r'<span class="memo-tip" tabindex="0" data-tip="([^"]*)" '
            r'aria-describedby="tooltip-popover">([^<]*)</span>', row)
        assert m, f"{url}: 詳細が memo-tip の span で出ていません: {row}"
        # data-tip に全文、表示は先頭20字＋「…」。
        assert m.group(1) == _LONG_ATTRS_TEXT, m.group(1)
        assert m.group(2) == _LONG_ATTRS_TEXT[:20] + "…", m.group(2)
