"""発行者提出の別書類種別の書類CSV解析（Issue #978）。

書類CSV（type=5）のZIPに含まれる全CSV（本体と監査報告書）の
全行を、要素ID・項目名・コンテキスト・単位・値のまま返す
純粋関数だけを置く。項目の選別はしない。書類種別ごとに様式と
要素が大きく違い、表示・供給の項目が未定の段階で選別すると、
閲覧期間切れ後に取り直せない要素を失うためである。将来の
項目抽出は蓄積済みの行から行う。

例外は住所系の要素で、既存方針どおり抽出・保存しない
（docs/data-sources.md）。「IssuesToAddressEtc」のように
住所と無関係な要素名に Address を含むものは除かない。
"""

import csv
import io
import zipfile

_CSV_HEADER = ["要素ID", "項目名", "コンテキストID", "相対年度",
               "連結・個別", "期間・時点", "ユニットID", "単位", "値"]

def _is_address_element(element_id):
    """住所・電話・連絡先の要素かどうか。

    ローカル名に Address／Telephone を含むものを除く。
    AddressMajorShareholders（大株主の住所）や表紙の
    AddressOfRegisteredHeadquarterCoverPage 等が該当する。
    「IssuesToAddressEtc」（対処すべき課題）のように住所と
    無関係な要素名は除かない。
    """
    local_name = element_id.partition(":")[2] or element_id
    if "IssuesToAddress" in local_name:
        return False
    return "Address" in local_name or "Telephone" in local_name


def parse_issuer_document_zip(zip_bytes):
    """書類CSVのZIPから全CSVの全行をdictのlistで返す。

    ファイル名順・行順を保ち、row_no は住所系の除外後の通し
    番号にする。空行は除く。値の列より後ろに列がある行は
    タブで繋いで値とする（値を落とさないため）。ZIPでない・
    CSVが無い・ヘッダが想定と違う・列数が不足する場合は
    理由付き ValueError。
    """
    try:
        archive = zipfile.ZipFile(io.BytesIO(zip_bytes))
    except zipfile.BadZipFile as e:
        raise ValueError("書類の取得結果がZIPではありません") from e
    names = sorted(
        name for name in archive.namelist()
        if name.lower().endswith(".csv"))
    if not names:
        raise ValueError("書類の取得結果にCSVが含まれていません")
    rows = []
    for name in names:
        for cells in _read_csv(archive.read(name), name):
            if _is_address_element(cells[0]):
                continue
            rows.append({
                "row_no": len(rows),
                "csv_file_name": name,
                "element_id": cells[0],
                "item_name": cells[1],
                "context_id": cells[2],
                "relative_year": cells[3],
                "consolidated_individual": cells[4],
                "period_instant": cells[5],
                "unit_id": cells[6],
                "unit": cells[7],
                "value_text": "\t".join(cells[8:]),
            })
    return rows


def _read_csv(content, name):
    try:
        text = content.decode("utf-16")
    except UnicodeDecodeError as e:
        raise ValueError(
            f"書類CSVをUTF-16として読み取れませんでした（{name}）"
        ) from e
    rows = list(csv.reader(io.StringIO(text), delimiter="\t"))
    if not rows or [cell.strip() for cell in rows[0]] != _CSV_HEADER:
        raise ValueError(
            f"書類CSVのヘッダが想定の形式ではありません（{name}）")
    body = []
    for row in rows[1:]:
        if not row or not any(cell.strip() for cell in row):
            continue
        if len(row) < len(_CSV_HEADER):
            raise ValueError(
                f"書類CSVの行の列数が不足しています（{name}）")
        body.append(row)
    return body
