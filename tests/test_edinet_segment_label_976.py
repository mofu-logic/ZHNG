"""Issue #976: セグメント日本語名をラベルファイルから引く。

仕様（Issue #976 本文）:
- 報告セグメント行のある書類だけ type=1 を追加取得し、
  _lab.xml の loc→labelArc→label から日本語名を引いて
  セグメント行に name として併せて蓄積する。
- ラベル優先順位は標準ラベル > terseLabel > verboseLabel、
  言語は日本語優先。角括弧接尾辞は蓄積時に除去する。
- 名前が無い報告セグメントは表示で汎用名、AI文脈で
  メンバーキーに落とす。その他・調整額は区分の呼称のまま。
- 対応表の版を11から12へ上げる。

フィクスチャは実物の形に沿って合成し、名前と金額は架空。
"""
import asyncio
import io
import zipfile
from datetime import date
from types import SimpleNamespace

import pytest

from app.core.ai_segment_composition import format_segment_composition
from app.core.annual_trend import build_annual_trend
from app.edinet_financial_items import EXTRACTION_MAPPING_VERSION
from app.edinet_financial_jobs import _fetch_and_parse
from app.edinet_segment_label import (
    attach_segment_names,
    parse_segment_labels,
)
from test_edinet_financials_432 import (
    CURRENT_VALUES,
    PRIOR_VALUES,
    _FakeResponse,
    _annual_rows,
    _csv_row,
    _financial_csv_bytes,
    _zip_bytes,
)

EXT = "jpcrp030000-asr_E99999-000"
JP_ELEMENT = "jpcrp_cor:RevenuesFromExternalCustomers"


def _label_zip(entries, *, lab_name="XBRL/PublicDoc/jpcrp030000-asr-001_E99999-000_2026-03-31_01_2026-06-25_lab.xml"):
    """entries: [(要素ID, [(role, lang, text), ...]), ...]"""
    locs, arcs, labels = [], [], []
    for i, (element_id, variants) in enumerate(entries):
        locs.append(
            f'<link:loc xlink:type="locator" '
            f'xlink:href="taxonomy.xsd#{element_id}" '
            f'xlink:label="loc{i}"/>')
        for j, (role, lang, text) in enumerate(variants):
            arcs.append(
                f'<link:labelArc xlink:type="arc" '
                f'xlink:arcrole="http://www.xbrl.org/2003/arcrole/concept-label" '
                f'xlink:from="loc{i}" xlink:to="lab{i}_{j}"/>')
            labels.append(
                f'<link:label xlink:type="resource" xlink:label="lab{i}_{j}" '
                f'xlink:role="http://www.xbrl.org/2003/role/{role}" '
                f'xml:lang="{lang}">{text}</link:label>')
    xml = (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<link:linkbase '
        'xmlns:link="http://www.xbrl.org/2003/linkbase" '
        'xmlns:xlink="http://www.w3.org/1999/xlink">'
        '<link:labelLink xlink:type="extended" '
        'xlink:role="http://www.xbrl.org/2003/role/link">'
        + "".join(locs + arcs + labels)
        + "</link:labelLink></link:linkbase>")
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr(lab_name, xml.encode("utf-8"))
        archive.writestr("XBRL/PublicDoc/dummy.htm", b"<html/>")
    return buffer.getvalue()


def test_parse_labels_strips_prefix_and_bracket_suffix():
    labels = parse_segment_labels(_label_zip([
        (f"{EXT}_AlphaBusinessReportableSegmentMember",
         [("label", "ja", "アルファ事業 [メンバー]")]),
        (f"{EXT}_BetaBusinessReportableSegmentsMember",
         [("label", "ja", "ベータ事業［報告セグメント］")]),
        (f"{EXT}_GammaMember", [("label", "ja", "ガンマ事業")]),
    ]))
    assert labels == {
        "AlphaBusinessReportableSegmentMember": "アルファ事業",
        "BetaBusinessReportableSegmentsMember": "ベータ事業",
        "GammaMember": "ガンマ事業",
    }


def test_parse_labels_priority_role_then_language():
    labels = parse_segment_labels(_label_zip([
        (f"{EXT}_AlphaMember", [
            ("verboseLabel", "ja", "アルファ事業（詳細）"),
            ("terseLabel", "ja", "アルファ"),
            ("label", "en", "Alpha Business"),
            ("label", "ja", "アルファ事業"),
        ]),
        (f"{EXT}_BetaMember", [
            ("verboseLabel", "ja", "ベータ事業（詳細）"),
            ("terseLabel", "ja", "ベータ"),
        ]),
    ]))
    assert labels == {"AlphaMember": "アルファ事業", "BetaMember": "ベータ"}


def test_parse_labels_missing_lab_file_is_empty():
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr("XBRL/PublicDoc/dummy.htm", b"<html/>")
    assert parse_segment_labels(buffer.getvalue()) == {}


def test_parse_labels_bad_zip_raises():
    with pytest.raises(ValueError):
        parse_segment_labels(b"not a zip")


def test_attach_names_only_reportable_with_label():
    segment_sales = {
        "current": {"total_external_sales": 100, "segments": [
            {"member_key": "AlphaMember", "kind": "reportable",
             "external_sales": 60},
            {"member_key": "OldMember", "kind": "reportable",
             "external_sales": 30},
            {"member_key": "OtherMember", "kind": "other",
             "external_sales": 10},
            {"member_key": "ReconcilingItemsMember",
             "kind": "reconciling", "external_sales": None},
        ]},
        "prior": {"total_external_sales": None, "segments": []},
    }
    attach_segment_names(segment_sales, {"AlphaMember": "アルファ事業"})
    segments = segment_sales["current"]["segments"]
    assert segments[0]["name"] == "アルファ事業"
    assert all("name" not in s for s in segments[1:])


def _segment_period(segment):
    return {"period_end": date(2026, 3, 31), "values": {},
            "segment_sales": segment}


def test_annual_trend_uses_name_and_generic_fallback():
    segment = {"total_external_sales": 100_000_000_000, "segments": [
        {"member_key": "AlphaMember", "kind": "reportable",
         "external_sales": 60_000_000_000, "name": "アルファ事業"},
        {"member_key": "BetaMember", "kind": "reportable",
         "external_sales": 30_000_000_000},
        {"member_key": "OtherMember", "kind": "other",
         "external_sales": 10_000_000_000},
    ]}
    trend = build_annual_trend([_segment_period(segment)], None, {})
    assert [r["name"] for r in trend["segment"]["rows"]] == [
        "アルファ事業", "セグメント2", "その他"]


def test_ai_context_uses_name_and_member_key_fallback():
    segment = {"total_external_sales": 100_000_000_000, "segments": [
        {"member_key": "AlphaMember", "kind": "reportable",
         "external_sales": 60_000_000_000, "name": "アルファ事業"},
        {"member_key": "BetaMember", "kind": "reportable",
         "external_sales": 30_000_000_000},
        {"member_key": "OtherMember", "kind": "other",
         "external_sales": 10_000_000_000},
    ]}
    text = "\n".join(format_segment_composition(
        [_segment_period(segment)]))
    assert "| アルファ事業 |" in text
    assert "| BetaMember |" in text
    assert "| その他 |" in text
    assert "日本語名が含まれない" not in text


def test_mapping_version_is_12():
    assert EXTRACTION_MAPPING_VERSION == 12


class _FakeClient:
    def __init__(self, responses):
        self.responses = responses  # type -> _FakeResponse
        self.requests = []

    async def get(self, url, params=None, **kw):
        self.requests.append(dict(params or {}))
        return self.responses[params["type"]]


def _csv_zip_with_segment():
    rows = _annual_rows(CURRENT_VALUES, PRIOR_VALUES)
    rows += [
        _csv_row(JP_ELEMENT,
                 f"CurrentYearDuration_{EXT}AlphaMember",
                 60_000_000_000),
        _csv_row(JP_ELEMENT, "CurrentYearDuration", 60_000_000_000),
    ]
    return _zip_bytes(_financial_csv_bytes(rows))


def _fetch(client):
    state = {"fetched": 0}
    sleeps = []

    async def sleep(seconds):
        sleeps.append(seconds)

    result = asyncio.run(_fetch_and_parse(
        client, "test-key", {"doc_id": "S100TEST1"}, 1.0, sleep,
        state, SimpleNamespace(HTTPError=Exception)))
    return result, sleeps


def test_fetch_adds_type1_only_when_reportable_segment():
    label_zip = _label_zip([
        (f"{EXT}_AlphaMember", [("label", "ja", "アルファ事業 [メンバー]")]),
    ])
    client = _FakeClient({
        "5": _FakeResponse(200, _csv_zip_with_segment()),
        "1": _FakeResponse(200, label_zip),
    })
    result, sleeps = _fetch(client)
    assert [r["type"] for r in client.requests] == ["5", "1"]
    assert sleeps == [1.0]
    segments = result["segment_sales"]["current"]["segments"]
    assert segments[0]["name"] == "アルファ事業"


def test_fetch_without_segment_skips_type1():
    rows = _annual_rows(CURRENT_VALUES, PRIOR_VALUES)
    client = _FakeClient({
        "5": _FakeResponse(200, _zip_bytes(_financial_csv_bytes(rows))),
    })
    result, _ = _fetch(client)
    assert [r["type"] for r in client.requests] == ["5"]
    assert result["segment_sales"]["current"]["segments"] == []


def test_fetch_type1_http_error_fails_job():
    client = _FakeClient({
        "5": _FakeResponse(200, _csv_zip_with_segment()),
        "1": _FakeResponse(500, b""),
    })
    with pytest.raises(Exception) as excinfo:
        _fetch(client)
    assert "500" in str(excinfo.value)
    assert "test-key" not in str(excinfo.value)
