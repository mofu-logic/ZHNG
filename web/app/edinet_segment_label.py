"""EDINETラベルファイルからのセグメント日本語名の抽出（#976）。

書類CSV（type=5）にセグメントの日本語名は含まれないため、
同じ書類のXBRL一式（type=1）に入るラベルファイル（_lab.xml）
から、loc（要素ID）→labelArc→label をたどって引く。要素ID
から会社拡張接頭辞を除くと、蓄積済みのメンバーキー
（edinet_segment_csv）と一致する。

ラベルの優先順位は標準ラベル（role=label）＞terseLabel＞
verboseLabel、言語は日本語（ja）優先。末尾の角括弧接尾辞
（［メンバー］等）は分類上の標識で名前の一部ではないため、
蓄積時に除去して表示可能な名前として保持する（表示・
AI文脈の両消費者で同じ整形を繰り返さないため）。
"""

import io
import re
import zipfile
import xml.etree.ElementTree as ET

_LINK = "{http://www.xbrl.org/2003/linkbase}"
_XLINK = "{http://www.w3.org/1999/xlink}"
_XML_LANG = "{http://www.w3.org/XML/1998/namespace}lang"

# 会社拡張接頭辞（jpcrp030000-asr_E99999-000_ 等）。要素IDでは
# メンバー名との間に "_" が入る。edinet_segment_csv の
# _EXTENSION_PREFIX と同じ形に "_" を足したもの。
_EXTENSION_PREFIX = re.compile(r"^[a-z]+\d+-[a-z]+_E\d+-\d+_")

# 末尾の角括弧接尾辞（半角・全角）。名前本体が空になる場合は
# 除去しない。
_BRACKET_SUFFIX = re.compile(r"\s*[\[［][^\]］]*[\]］]\s*$")

# ラベル種類の優先順位（小さいほど優先）。未知の種類は最後。
_ROLE_PRIORITY = {
    "http://www.xbrl.org/2003/role/label": 0,
    "http://www.xbrl.org/2003/role/terseLabel": 1,
    "http://www.xbrl.org/2003/role/verboseLabel": 2,
}


def parse_segment_labels(zip_bytes):
    """type=1のZIPから {メンバーキー: 日本語名} を返す（#976）。

    ラベルファイル（*_lab.xml）が無いZIPでは空dict（名前なしで
    続行する）。ZIPとして読めない・XMLが壊れている場合は
    ValueError（呼び出し側でジョブ失敗として再試行可能にする）。
    同じメンバーに複数ラベルがある場合は種類・言語の優先順位で
    1つに決める。
    """
    try:
        archive = zipfile.ZipFile(io.BytesIO(zip_bytes))
    except zipfile.BadZipFile as e:
        raise ValueError("書類ZIP（type=1）が読めません") from e
    names = [n for n in archive.namelist()
             if n.rsplit("/", 1)[-1].endswith("_lab.xml")]
    labels = {}
    for name in names:
        try:
            root = ET.fromstring(archive.read(name))
        except ET.ParseError as e:
            raise ValueError(
                "ラベルファイル（_lab.xml）が読めません") from e
        _collect_labels(root, labels)
    return {key: text for key, (_, text) in labels.items()}


def _collect_labels(root, labels):
    locs = {}
    resources = {}
    arcs = []
    for element in root.iter():
        if element.tag == f"{_LINK}loc":
            href = element.get(f"{_XLINK}href") or ""
            element_id = href.rsplit("#", 1)[-1]
            locs[element.get(f"{_XLINK}label")] = element_id
        elif element.tag == f"{_LINK}label":
            resources[element.get(f"{_XLINK}label")] = element
        elif element.tag == f"{_LINK}labelArc":
            arcs.append(element)
    for arc in arcs:
        element_id = locs.get(arc.get(f"{_XLINK}from"))
        resource = resources.get(arc.get(f"{_XLINK}to"))
        if not element_id or resource is None:
            continue
        text = _clean_name(resource.text or "")
        if not text:
            continue
        key = _EXTENSION_PREFIX.sub("", element_id)
        rank = (_ROLE_PRIORITY.get(resource.get(f"{_XLINK}role"), 3),
                0 if (resource.get(_XML_LANG) or "").startswith("ja")
                else 1)
        if key not in labels or rank < labels[key][0]:
            labels[key] = (rank, text)


def _clean_name(text):
    cleaned = _BRACKET_SUFFIX.sub("", text.strip()).strip()
    return cleaned or text.strip()


def attach_segment_names(segment_sales, labels):
    """報告セグメント行に名前を併せて蓄積する形へ整える（#976）。

    labels に無いメンバー（前期列だけに現れる改名・廃止分等）は
    name を付けず、表示側の汎用名／AI文脈のメンバーキーで
    受ける。その他・調整額は区分の呼称で出すため付けない。
    """
    for period in segment_sales.values():
        for segment in period.get("segments") or []:
            if segment.get("kind") != "reportable":
                continue
            name = labels.get(segment.get("member_key"))
            if name:
                segment["name"] = name
    return segment_sales


def has_reportable_segment(segment_sales):
    """追加取得（type=1）が要る書類かどうか（#976）。"""
    return any(
        segment.get("kind") == "reportable"
        for period in segment_sales.values()
        for segment in period.get("segments") or [])
