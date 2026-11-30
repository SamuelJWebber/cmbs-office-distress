"""Fixture-proven tests for the v0.4 refinance-risk parser fields.

The element names are unverified against real EX-102 filings; these tests prove only that
the parser reads them from the synthetic fixtures as designed.
"""

from __future__ import annotations

import datetime as dt
from pathlib import Path

from cmbs_distress.parser import normalise_rate, parse_bool, parse_file, parse_xml_bytes

FIX = Path(__file__).parent / "fixtures"
P2 = FIX / "synthetic_cmbs_absee_2026_10.xml"
TRUST_B = FIX / "synthetic_cmbs_absee_trust_b_2026_11.xml"


def _by_id(path):
    return {l.asset_number: l for l in parse_file(path).loans}


def test_new_fields_parse_from_period_two_fixture():
    a = _by_id(P2)
    l2 = a["LN-002"]
    assert l2.noi_recent == 6_300_000
    assert l2.noi_securitization == 7_600_000
    assert l2.note_rate == 0.041
    assert l2.interest_only is True
    assert l2.financials_end_date == dt.date(2026, 6, 30)
    assert l2.valuation_date == dt.date(2026, 10, 20)
    assert l2.valuation_securitization_date == dt.date(2017, 4, 1)
    assert l2.loan_structure_code == "PP" and l2.is_pari_passu
    assert l2.trust == "synthetic_cmbs_absee_2026_10"
    assert a["LN-003"].interest_only is False


def test_percent_scale_rate_is_rescaled_with_a_note():
    r = parse_file(P2)
    ln6 = {l.asset_number: l for l in r.loans}["LN-006"]
    assert abs(ln6.note_rate - 0.048) < 1e-12
    assert any("LN-006: note rate reported as a percent" in n for n in r.notes)
    assert normalise_rate(None) == (None, False)
    assert normalise_rate(0.05) == (0.05, False)


def test_modification_extension_and_ard_fields():
    a = _by_id(P2)
    ln13 = a["LN-013"]
    assert ln13.modification_code == "1" and ln13.is_modified and ln13.is_extended
    assert ln13.modification_date == dt.date(2026, 6, 1)
    assert ln13.maturity_date == dt.date(2027, 10, 1)
    assert ln13.effective_maturity_date == dt.date(2028, 10, 1)
    assert ln13.refi_date == dt.date(2028, 10, 1)
    ln7 = a["LN-007"]
    assert ln7.is_modified and not ln7.is_extended  # rate relief, not an extension
    ln14 = a["LN-014"]
    assert ln14.ard_date == dt.date(2027, 7, 1)
    assert ln14.maturity_date == dt.date(2030, 7, 1)
    assert ln14.refi_date == dt.date(2027, 7, 1)  # the ARD, not final maturity


def test_matured_outstanding_flag():
    a = _by_id(P2)
    assert a["LN-001"].matured_outstanding  # matured 2026-09-01, still $80M
    assert a["LN-004"].matured_outstanding  # matured 2026-11-01, as of 2026-11-15
    assert not a["LN-005"].matured_outstanding  # matured but zero balance
    assert not a["LN-002"].matured_outstanding


def test_noi_is_summed_over_property_blocks():
    ln9 = _by_id(P2)["LN-009"]
    assert ln9.property_count == 2
    assert ln9.noi_recent == 4_000_000  # 3.1M + 0.9M
    assert ln9.noi_securitization == 3_700_000


def test_partial_noi_over_property_blocks_is_none_with_note():
    xml = b"""<assetData><assets><assetNumber>X</assetNumber>
    <property><mostRecentNetOperatingIncomeAmount>100</mostRecentNetOperatingIncomeAmount></property>
    <property><propertyName>no noi</propertyName></property></assets></assetData>"""
    r = parse_xml_bytes(xml)
    assert r.loans[0].noi_recent is None
    assert any("missing on some property blocks" in n for n in r.notes)


def test_missing_new_fields_stay_none():
    b = _by_id(TRUST_B)
    tb4 = b["TB-04"]
    assert tb4.noi_recent is None and tb4.dscr is None and tb4.financials_end_date is None
    # the v0.2 fixture carries none of the new labels: everything None, nothing coerced to 0
    p1 = {l.asset_number: l for l in parse_file(FIX / "synthetic_cmbs_absee.xml").loans}["LN-001"]
    for attr in ("noi_recent", "note_rate", "interest_only", "financials_end_date", "valuation_date",
                 "modification_code", "ard_date", "loan_structure_code"):
        assert getattr(p1, attr) is None, attr


def test_parse_bool_and_unknown_codes_noted():
    assert parse_bool("Y") is True and parse_bool("false") is False and parse_bool("maybe") is None
    xml = b"""<assetData><assets><assetNumber>X</assetNumber><interestOnlyIndicator>maybe</interestOnlyIndicator>
    <modificationCode>77</modificationCode></assets></assetData>"""
    r = parse_xml_bytes(xml)
    assert r.loans[0].interest_only is None
    assert any("interestOnlyIndicator" in n for n in r.notes)
    assert any("unknown modificationCode" in n for n in r.notes)


def test_namespaced_new_labels_parse():
    xml = b"""<x:assetData xmlns:x="urn:any"><x:assets><x:assetNumber>N</x:assetNumber>
    <x:hyperAmortizingDate>2027-01-01</x:hyperAmortizingDate>
    <x:property><x:mostRecentNetOperatingIncomeAmount>5</x:mostRecentNetOperatingIncomeAmount></x:property>
    </x:assets></x:assetData>"""
    l = parse_xml_bytes(xml).loans[0]
    assert l.ard_date == dt.date(2027, 1, 1) and l.noi_recent == 5
