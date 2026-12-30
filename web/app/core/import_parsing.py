"""保有 CSV インポートのパース部。

services.py から切り出した holdings CSV import のパース節
（Issue #181 単位4）。振る舞いは変えない（純粋な移動）。

db.py と config.py にのみ依存する services.py の方針を引き継ぎ、
このモジュールは config.py の ACCOUNT_TYPES にのみ依存し、
他のサービス層モジュールに依存しない（循環 import を作らない）。
パースは純粋関数で、DB には触れない。
"""

import csv
import io
from decimal import Decimal, InvalidOperation

from app.config import ACCOUNT_TYPES


# ------------------------------------------------------------ holdings CSV import
# The bulk counterpart of the manual add: a broker holdings CSV is
# mapped onto holdings columns (each item named by header text or by
# 1-based column number) and applied row by row in one of three
# modes. Creations and changes are recorded as holding_events with
# kind / source_type "import", so an import sits on the same ledger
# as every other change on the same ledger.


class ImportFormatError(Exception):
    """The uploaded file cannot be imported at all (the caller
    turns this into a 422 and nothing is imported)."""


class ImportRowError(Exception):
    """One CSV row cannot be imported; the row is reported in the
    result's failures and the remaining rows still go through."""


#: The items a CSV column can be mapped onto, in form-field order.
IMPORT_FIELDS = (
    "code", "account_type", "avg_price", "shares",
)

_IMPORT_INT_FIELDS = (
    ("shares", "株数"),
)


def decode_import_text(raw):
    """Decode an uploaded CSV: UTF-8 (BOM tolerated) first, then
    Shift_JIS (cp932, what Japanese brokers and Excel produce).
    Returns None when neither encoding can read the bytes."""
    for encoding in ("utf-8-sig", "cp932"):
        try:
            return raw.decode(encoding)
        except UnicodeDecodeError:
            continue
    return None


def resolve_import_rows(text, mapping, has_header=None):
    """Resolve the column mapping against the CSV text.

    `mapping` maps item names (IMPORT_FIELDS) to a header name or a
    1-based column number, per item; the two styles may be mixed.
    The first row is the header row when any item names a header
    (the names resolve against it) or when `has_header` is true
    (the explicit checkbox of Issue #529, for column-number
    mappings of a CSV that carries a header row). Without either,
    the first row is a data row, as before. Whether the first row
    is a header is never guessed from its values: a guessed skip
    could silently drop a genuine first data row.
    Returns ([(row_number, cells)], header_skipped) for the data
    rows, where cells maps each mapped item to its raw string
    (None when the row is shorter than the column) and
    header_skipped tells whether the first row was treated as the
    header row. Row numbers are 1-based physical line numbers
    (the header row is row 1); blank lines are ignored.
    Raises ImportFormatError for file-level problems.
    """
    reader = csv.reader(io.StringIO(text, newline=""))
    rows = []
    for row in reader:
        if any(cell.strip() for cell in row):
            rows.append((reader.line_num, row))
    if not rows:
        raise ImportFormatError("CSVにデータがありません")
    header_skipped = (
        has_header is True
        or any(not spec.isdigit() for spec in mapping.values())
    )
    header = None
    data_rows = rows
    if header_skipped:
        header = [cell.strip() for cell in rows[0][1]]
        data_rows = rows[1:]
    width = len(rows[0][1])
    index = {}
    problems = []
    for field, spec in mapping.items():
        if spec.isdigit():
            column = int(spec)
            if column < 1 or column > width:
                problems.append(
                    f"{field} の列番号 {column} が範囲外です"
                    f"（このCSVは{width}列です）")
            else:
                index[field] = column - 1
        elif header is not None and spec in header:
            index[field] = header.index(spec)
        else:
            problems.append(
                f"ヘッダに「{spec}」という列がありません")
    if problems:
        # カラムが合わないCSVはインポート前に止めて何も取り込ま
        # ない（Issue #914 判断点4）。不足をすべて示し、別の設定を
        # 選ぶかカラム設定を確認・変更するよう案内する。
        raise ImportFormatError(
            "カラム設定がこのCSVに合いません。何も取り込んで"
            "いません。\n" + "\n".join(problems)
            + "\n別の設定を選ぶか、カラム設定を確認・変更して"
            "ください")
    return [
        (number, {field: (row[i] if i < len(row) else None)
                   for field, i in index.items()})
        for number, row in data_rows
    ], header_skipped


def preview_import_first_row(text, mapping, has_header=None):
    """先頭データ行の対応付けプレビュー（Issue #914 判断点4）。

    列番号指定では位置ずれまでは判別できないため、先頭データ行に
    対応付けた値を任意で見られるようにする。取り込みはしない。
    カラムが合わない場合は resolve_import_rows と同じく
    ImportFormatError。データ行が無い場合も同じ。
    """
    rows, header_skipped = resolve_import_rows(
        text, mapping, has_header=has_header)
    if not rows:
        raise ImportFormatError(
            "プレビューできるデータ行がありません。"
            "ヘッダ行だけのCSVではないか確認してください")
    return rows[0][1], header_skipped


def parse_import_row(cells):
    """Turn one row's raw cells into typed values.

    The result carries only the mapped items (plus code and
    account_type, which always resolve: an unmapped or empty
    account means 特定, and a named account outside the allowlist
    (ACCOUNT_TYPES) is a row error. Numbers may carry comma
    separators.
    avg_price comes back as a Decimal so the baseline's absolute
    average price stays exact. Raises ImportRowError with the
    reason when the row cannot be imported.
    """
    code = (cells.get("code") or "").strip().upper()
    if not code:
        raise ImportRowError("銘柄コードが空です")
    values = {"code": code}
    account = (cells.get("account_type") or "").strip() or "特定"
    if account not in ACCOUNT_TYPES:
        # The cell value itself stays out of the reason: with a
        # mis-mapped column it could be an amount or other CSV
        # data, and reasons are also kept in the log (Issue #529).
        # The row number points back at the CSV.
        raise ImportRowError(
            "口座が不正です（"
            + "・".join(ACCOUNT_TYPES)
            + "のいずれか）"
        )
    values["account_type"] = account
    if "avg_price" in cells:
        cell = (cells["avg_price"] or "").replace(",", "").strip()
        try:
            price = Decimal(cell)
        except InvalidOperation:
            raise ImportRowError("平均取得単価が数値として解釈できません")
        if not price.is_finite():
            raise ImportRowError("平均取得単価が数値として解釈できません")
        if price < 0:
            raise ImportRowError("平均取得単価が負の値です")
        values["avg_price"] = price
    for field, label in _IMPORT_INT_FIELDS:
        if field not in cells:
            continue
        cell = (cells[field] or "").replace(",", "").strip()
        try:
            number = int(cell)
        except ValueError:
            raise ImportRowError(f"{label}が数値として解釈できません")
        if number < 0:
            raise ImportRowError(f"{label}が負の値です")
        values[field] = number
    return values


