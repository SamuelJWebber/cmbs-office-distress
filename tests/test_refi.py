"""Fixture-proven tests for refinance-risk analytics (refi.py), on hand-computed loans.

Every number here is synthetic. Input labels are unverified against real EX-102 filings.
"""

from __future__ import annotations

import datetime as dt
from pathlib import Path

import pytest

from cmbs_distress.parser import Loan, parse_files
from cmbs_distress.refi import (
    RefiAssumptions,
    build_exposures,
    debt_yield,
    debt_yield_summary,
    dedupe_summary,
    dscr_age_bucket,
    fingerprint,
    loan_constant,
    modification_summary,
    reappraisal_status,
    refi_report,
    refi_summary,
    refi_test,
    staleness_summary,
)

FIX = Path(__file__).parent / "fixtures"
P2 = FIX / "synthetic_cmbs_absee_2026_10.xml"
TRUST_B = FIX / "synthetic_cmbs_absee_trust_b_2026_11.xml"
AS_OF = dt.date(2026, 11, 15)
IO_8 = RefiAssumptions(rate=0.08, amort_years=None)  # constant = 8% exactly: easy hand maths


def mk(asset="X", *, bal=100.0, noi=10.0, val=200.0, sec=200.0, trust="T1", name="Tower", city="Boston",
       state="MA", mat=dt.date(2027, 6, 1), typ="OF", **kw) -> Loan:
    base = dict(
        asset_number=asset, property_name=name, property_type_code=typ, property_type="Office" if typ == "OF" else "Other",
        property_city=city, property_state=state, metro="Boston", valuation_securitization=sec,
        most_recent_valuation=val, dscr=kw.pop("dscr", 1.5), occupancy=0.9, special_servicer_transfer_date=None,
        maturity_date=mat, current_balance=bal, realized_loss=None, reporting_period_end=AS_OF,
        noi_recent=noi, trust=trust,
    )
    base.update(kw)
    return Loan(**base)


def one(loan: Loan):
    (e,) = build_exposures([loan])
    return e


# ------------------------------------------------------------------ constants and debt yield


def test_loan_constant_io_and_amortising():
    assert loan_constant(0.08, None) == 0.08
    assert loan_constant(0.08, 0) == 0.08
    # 7% / 30y monthly annuity: 12 * 0.0058333 / (1 - 1.0058333^-360) = 0.079836 (the textbook $6.653 per $1,000 a month)
    assert loan_constant(0.07, 30) == pytest.approx(0.079836, abs=1e-6)
    assert loan_constant(0.0, 25) == pytest.approx(0.04)


def test_debt_yield_hand_computed_and_missing_noi_is_none():
    assert debt_yield(one(mk(noi=9.0, bal=100.0))) == 0.09
    assert debt_yield(one(mk(noi=None))) is None


# ------------------------------------------------------------------ the refinance test


def test_refi_boundaries_pass_exactly_at_thresholds():
    # NOI 10 / bal 100 -> DY 10.0% (= min); IO 8% -> DSCR 10/8 = 1.25x (= min); LTV 65/100 -> 65% (= max)
    t = refi_test(one(mk(noi=10.0, bal=100.0, val=100.0 / 0.65)), IO_8)
    t2 = refi_test(one(mk(noi=10.0, bal=65.0 * 1.0, val=100.0)), IO_8)
    assert t2["ltv"] == 0.65 and t2["legs"]["ltv"] is True
    assert t["debt_yield"] == 0.10 and t["legs"]["debt_yield"] is True
    assert t["dscr_refi"] == 1.25 and t["legs"]["dscr"] is True
    assert t["legs"]["ltv"] is True and t["verdict"] == "pass"


def test_refi_fails_just_past_each_threshold():
    t = refi_test(one(mk(noi=9.99, bal=100.0, val=100.0)), IO_8)
    assert t["legs"] == {"dscr": False, "debt_yield": False, "ltv": False}
    assert t["verdict"] == "fail" and t["fails_all"]
    # only LTV fails: 65.01%
    t = refi_test(one(mk(noi=20.0, bal=65.01, val=100.0)), IO_8)
    assert t["legs"] == {"dscr": True, "debt_yield": True, "ltv": False} and t["verdict"] == "fail"
    assert not t["fails_all"]


def test_missing_noi_is_unknown_not_fail():
    t = refi_test(one(mk(noi=None, bal=50.0, val=100.0)), IO_8)
    assert t["legs"] == {"dscr": None, "debt_yield": None, "ltv": True}
    assert t["verdict"] == "unknown"
    # but a reported failing leg still fails the loan even when NOI is missing
    t = refi_test(one(mk(noi=None, bal=90.0, val=100.0)), IO_8)
    assert t["verdict"] == "fail"


def test_amortising_constant_makes_dscr_leg_tighter_than_io():
    e = one(mk(noi=10.0, bal=100.0, val=200.0))
    assert refi_test(e, RefiAssumptions(rate=0.07, amort_years=None))["legs"]["dscr"] is True  # 10/7 = 1.43x
    t = refi_test(e, RefiAssumptions(rate=0.07, amort_years=30))  # 10/7.98 = 1.2526x
    assert t["dscr_refi"] == pytest.approx(1.25257, abs=1e-5) and t["legs"]["dscr"] is True
    assert refi_test(e, RefiAssumptions(rate=0.0705, amort_years=30))["legs"]["dscr"] is False


def test_refi_window_uses_ard_and_extension_and_includes_matured():
    a = RefiAssumptions()
    ard = mk("ARD", mat=dt.date(2031, 1, 1), ard_date=dt.date(2027, 3, 1))
    ext = mk("EXT", name="Ext", mat=dt.date(2028, 1, 1), post_modification_maturity_date=dt.date(2029, 1, 1))
    old = mk("OLD", name="Old", mat=dt.date(2025, 5, 1))
    far = mk("FAR", name="Far", mat=dt.date(2030, 1, 1))
    s = refi_summary(build_exposures([ard, ext, old, far]), a)
    assert {r["exposure"].lead.asset_number for r in s["rows"]} == {"ARD", "OLD"}
    assert list(s["by_year"]) == ["≤ 2026", "2027"]


def test_refi_summary_shares_office_vs_other_hand_computed():
    a = IO_8
    loans = [
        mk("O1", name="A", bal=100.0, noi=12.0, val=200.0),  # pass
        mk("O2", name="B", bal=300.0, noi=24.0, val=400.0),  # DY 8% fail, DSCR 1.0 fail, LTV 75% fail
        mk("R1", name="C", typ="RT", bal=100.0, noi=None, val=100.0),  # LTV 100% fail; others unknown
    ]
    g = refi_summary(build_exposures(loans), a)["groups"]
    assert g["office"]["balance"] == 400.0
    assert g["office"]["fail_any_share"] == 0.75 and g["office"]["pass_share"] == 0.25
    assert g["office"]["fail_all_share"] == 0.75
    assert g["office"]["legs"]["ltv"]["fail_share"] == 0.75
    assert g["other"]["fail_any_share"] == 1.0 and g["other"]["fail_all_share"] == 0.0
    assert g["other"]["legs"]["debt_yield"]["reported_share"] == 0.0
    assert g["all"]["fail_any_share"] == 0.8


# ------------------------------------------------------------------ dedupe


def test_split_loan_counted_once_and_balance_summed():
    a = mk("A-7", bal=55.0, noi=6.3, val=66.5, trust="TA", loan_structure_code="PP")
    b = mk("B-1", bal=15.0, noi=6.3, val=66.5, trust="TB", loan_structure_code="PP")
    other = mk("A-8", name="Other Bldg", bal=10.0, trust="TA")
    exps = build_exposures([a, b, other])
    assert len(exps) == 2
    split = next(e for e in exps if e.is_collapsed)
    assert split.balance == 70.0 and split.trusts == ["TA", "TB"]
    assert debt_yield(split) == 0.09  # 6.3 / 70, not 6.3 / 55 = 11.45%
    d = dedupe_summary([a, b, other], exps)
    assert d["notes"] == 3 and d["exposures"] == 2 and d["balance"] == 80.0
    assert d["by_trust"] == {"TA": {"notes": 2, "balance": 65.0}, "TB": {"notes": 1, "balance": 15.0}}
    assert d["collapsed"][0]["note_only_debt_yield"]["A-7"] == pytest.approx(6.3 / 55)


def test_same_trust_fingerprint_is_not_merged_and_zero_balance_dropped():
    a = mk("A-1", trust="TA")
    b = mk("A-2", trust="TA")
    gone = mk("A-3", name="Paid Off", bal=0.0, trust="TA")
    assert len(build_exposures([a, b, gone])) == 2
    assert fingerprint(mk(name=None)) is None


def test_lone_pari_passu_note_is_incomplete_not_scored():
    e = one(mk("P", bal=25.0, noi=3.5, val=60.0, loan_structure_code="PP"))
    t = refi_test(e)
    assert t["verdict"] == "incomplete" and t["debt_yield"] is None and t["ltv"] is None


def test_fixture_split_across_two_synthetic_trusts():
    loans = parse_files([P2, TRUST_B]).loans
    rep = refi_report(loans)
    d = rep["dedupe"]
    assert d["notes"] == 20 and d["exposures"] == 19
    assert [n[1] for n in d["collapsed"][0]["notes"]] == ["LN-002", "TB-01"]
    assert d["collapsed"][0]["balance"] == 70_000_000
    assert d["collapsed"][0]["debt_yield"] == 0.09
    assert [i["asset"] for i in d["incomplete"]] == ["TB-06"]
    # dollars are not double counted: exposure balance equals the sum of note balances
    assert d["balance"] == sum(v["balance"] for v in d["by_trust"].values())


# ------------------------------------------------------------------ staleness


def test_dscr_age_buckets_boundaries():
    assert dscr_age_bucket(one(mk(financials_end_date=dt.date(2025, 11, 15)))) == "≤ 12 months"  # 12.0
    assert dscr_age_bucket(one(mk(financials_end_date=dt.date(2025, 6, 30)))) == "12–18 months"  # 16.5
    assert dscr_age_bucket(one(mk(financials_end_date=dt.date(2024, 12, 31)))) == "> 18 months"  # 22.5
    assert dscr_age_bucket(one(mk())) == "not reported"


def test_reappraised_and_not_reappraised_haircuts_are_separated():
    re1 = mk("R1", name="R1", sec=100.0, val=60.0, valuation_date=dt.date(2026, 5, 1),
             valuation_securitization_date=dt.date(2017, 1, 1))
    re2 = mk("R2", name="R2", sec=300.0, val=240.0, valuation_date=dt.date(2026, 1, 1),
             valuation_securitization_date=dt.date(2018, 1, 1))
    old = mk("N1", name="N1", sec=200.0, val=200.0, valuation_date=dt.date(2017, 1, 1),
             valuation_securitization_date=dt.date(2017, 1, 1))
    unk = mk("U1", name="U1", sec=100.0, val=50.0)
    assert reappraisal_status(one(re1)) == "re-appraised"
    assert reappraisal_status(one(old)) == "not re-appraised"
    assert reappraisal_status(one(unk)) == "unknown"
    v = staleness_summary(build_exposures([re1, re2, old, unk]))["valuation"]
    assert v["re-appraised"]["haircut"] == pytest.approx(1 - 300 / 400)  # value-weighted 25%, not mean 30%
    assert v["not re-appraised"]["haircut"] == 0.0
    assert v["unknown"]["haircut"] == 0.5
    # a pooled figure would read 1 - 550/700 = 21.4%: the module never reports one
    assert "haircut" not in staleness_summary(build_exposures([re1, old]))


def test_fixture_staleness_split():
    st = refi_report(parse_files([P2, TRUST_B]).loans)["staleness"]
    assert st["valuation"]["not re-appraised"]["count"] == 4  # TB-02..TB-05
    assert st["valuation"]["not re-appraised"]["haircut"] == 0.0
    assert st["dscr"]["> 18 months"]["count"] == 2  # LN-004 (19.5m), TB-02 (22.5m)


# ------------------------------------------------------------------ modifications


def test_modification_summary_fixture():
    m = modification_summary(build_exposures(parse_files([P2]).loans))
    assert m["modified"]["assets"] == ["LN-004", "LN-007", "LN-013"]
    assert m["extended"]["assets"] == ["LN-013"]
    assert m["matured_outstanding"]["assets"] == ["LN-001", "LN-004"]
    assert m["matured_outstanding"]["balance"] == 145_000_000
    assert m["ard"]["assets"] == ["LN-014"]
    assert list(m["by_type"]) == ["Maturity date extension", "Temporary rate reduction", "Forbearance"]


# ------------------------------------------------------------------ fixture headline (synthetic)


def test_fixture_refi_headline_default_assumptions():
    g = refi_report(parse_files([P2, TRUST_B]).loans)["refi"]["groups"]
    assert g["office"]["balance"] == 510_000_000
    assert g["office"]["fail_any_balance"] == 403_000_000
    assert g["office"]["pass_balance"] == 52_000_000  # LN-014, via its ARD
    assert g["office"]["incomplete_balance"] == 25_000_000  # TB-06
    assert g["other"]["balance"] == 101_000_000
    dy = debt_yield_summary(build_exposures(parse_files([P2, TRUST_B]).loans))
    assert dy["office"]["buckets"]["< 8%"]["balance"] == 205_000_000
