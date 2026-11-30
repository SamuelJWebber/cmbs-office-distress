"""Refinance-risk analytics: debt yield, a refinance test at stated terms, staleness of DSCR
and appraisals, modifications / extensions, and pari passu de-duplication across trusts.

Why this module exists
----------------------
Office CMBS losses since 2023 have come mostly from *maturity* default (the loan cannot be
refinanced) rather than term default. ``analytics.py`` flags term distress (DSCR < 1.00x,
occupancy < 75%, special servicing). This module asks the maturity question instead:
*at today's terms, could this loan be refinanced when it comes due?*

Unit of analysis: the exposure
------------------------------
Large office loans are split into pari passu notes held by several conduit trusts. Each
trust reports its own note balance, but NOI, DSCR and valuations describe the whole
property. So:

* **Dollars add across trusts** (each trust holds a different note), but **loan counts and
  per-loan ratios do not**. Debt yield on one note's balance overstates the true debt yield.
* An *exposure* collapses the notes of one loan found in different loaded trusts. Notes are
  matched on a fingerprint (normalised property name, city, state, maturity date) because
  ABS-EE carries no cross-trust loan identifier (unverified: from the specification as
  remembered). Two notes in the *same* trust are never merged.
* A note flagged pari passu (``loanStructureCode``) whose sisters are not loaded gets
  verdict ``"incomplete"``: its debt yield and refinance legs are left None, because the
  whole-loan balance is unknown. Where two or more notes are loaded, the exposure uses
  their sum; that still overstates debt yield if a further note sits in a trust not loaded.

Definitions (fixture-proven by tests/test_refi.py; every input label is unverified)
-------------------------------------------------------------------------------------
* **Debt yield** = most recent NOI / exposure balance. None when NOI is missing (never 0).
  Pool figures are value-weighted: sum(NOI) / sum(balance) over exposures reporting NOI.
  Buckets: < 8%, 8-10%, >= 10%.
* **Refinance test** (``RefiAssumptions``, editable; the rate is an assumption, never a
  market quote). The refinance amount is the current balance (exact for interest-only
  loans; for amortising loans it ignores the scheduled amortisation still to come, which
  makes the test slightly conservative). Three legs, each pass / fail / None (not reported):
    - DSCR at refinance = NOI / (balance x loan constant) >= 1.25x
    - debt yield >= 10%
    - LTV = balance / most recent valuation <= 65%
  Fail conditions are strict inequalities (DSCR < 1.25x, debt yield < 10%, LTV > 65%), so a
  value exactly at a threshold passes. Ratios are rounded to 10 decimals before comparing.
  Verdict: ``fail`` if any reported leg fails; ``pass`` if all three are reported and pass;
  ``unknown`` otherwise; ``incomplete`` for a lone pari passu note.
* **Refinance date** = the anticipated repayment date (ARD) if reported and earlier, else the
  final maturity after any reported extension. The window is refinance date in or before
  ``horizon_end`` (2028) with balance outstanding, so loans already past maturity count.
* **DSCR staleness** = reporting date minus ``mostRecentFinancialsEndDate``, in months:
  <= 12, 12-18, > 18 ("stale"), not reported.
* **Re-appraisal status**: re-appraised if ``mostRecentValuationDate`` is after
  ``valuationSecuritizationDate``; not re-appraised if it is the same or earlier; unknown if
  either date is missing. Haircuts are reported per status and never pooled into one figure:
  servicers re-appraise mostly loans already in trouble, so a pooled haircut mixes fresh
  marks on bad loans with issuance values on the rest and is biased toward zero.
"""

from __future__ import annotations

import datetime as dt
import re
from collections import defaultdict
from dataclasses import dataclass, field
from typing import Iterable

from .parser import MODIFICATION_LABELS, Loan

UNIVERSE_NOTE = (
    "Universe: SEC Form ABS-EE loan-level data covers publicly registered CMBS trusts (mostly "
    "conduits). Most single-asset single-borrower (SASB) office deals are sold under Rule 144A, "
    "file no ABS-EE, and are not in this data, although much office distress sits there."
)

DY_BUCKETS: tuple[tuple[str, float | None, float | None], ...] = (
    ("< 8%", None, 0.08),
    ("8–10%", 0.08, 0.10),
    ("≥ 10%", 0.10, None),
)

DSCR_AGE_BUCKETS = ("≤ 12 months", "12–18 months", "> 18 months", "not reported")
FRESH_DSCR_MONTHS = 12.0
STALE_DSCR_MONTHS = 18.0

REAPPRAISAL_GROUPS = ("re-appraised", "not re-appraised", "unknown")
LEGS = ("dscr", "debt_yield", "ltv")
LEG_LABELS = {
    "dscr": "DSCR at refinance terms",
    "debt_yield": "Debt yield",
    "ltv": "LTV on latest valuation",
}

_ROUND = 10


@dataclass(frozen=True)
class RefiAssumptions:
    """Refinance terms. The rate is a stated assumption, not a market quote."""

    rate: float = 0.07
    amort_years: int | None = 30  # None or 0 = interest-only
    min_dscr: float = 1.25
    min_debt_yield: float = 0.10
    max_ltv: float = 0.65
    horizon_end: int = 2028

    @property
    def constant(self) -> float:
        return loan_constant(self.rate, self.amort_years)

    def describe(self) -> str:
        amort = f"{self.amort_years}-year amortising" if self.amort_years else "interest-only"
        return (
            f"{self.rate * 100:.2f}% rate, {amort} (constant {self.constant * 100:.2f}%); "
            f"pass needs DSCR ≥ {self.min_dscr:.2f}x, debt yield ≥ {self.min_debt_yield * 100:.0f}%, "
            f"LTV ≤ {self.max_ltv * 100:.0f}%"
        )


def loan_constant(rate: float, amort_years: int | None) -> float:
    """Annual debt service per $1 of loan: the rate if interest-only, else a monthly-pay annuity x 12."""
    if not amort_years:
        return rate
    if rate == 0:
        return 1.0 / amort_years
    r = rate / 12.0
    n = amort_years * 12
    return 12.0 * r / (1.0 - (1.0 + r) ** -n)


def months_between(earlier: dt.date, later: dt.date) -> float:
    return round((later - earlier).days / 30.4375, 1)


def _norm(text: str | None) -> str:
    return re.sub(r"[^A-Z0-9]", "", (text or "").upper())


def fingerprint(loan: Loan) -> str | None:
    """Cross-trust match key for pari passu notes; None if a component is missing."""
    name, city, state = _norm(loan.property_name), _norm(loan.property_city), _norm(loan.property_state)
    if not (name and city and state and loan.maturity_date):
        return None
    return f"{name}|{city}|{state}|{loan.maturity_date.isoformat()}"


@dataclass
class Exposure:
    """One loan as an economic exposure: one or more notes across loaded trusts."""

    key: str
    notes: list[Loan]
    conflicts: list[str] = field(default_factory=list)

    @property
    def lead(self) -> Loan:
        return self.notes[0]

    @property
    def balance(self) -> float:
        return sum(n.current_balance or 0.0 for n in self.notes)

    @property
    def trusts(self) -> list[str]:
        return sorted({n.trust or "?" for n in self.notes})

    @property
    def is_office(self) -> bool:
        return self.lead.is_office

    @property
    def property_type(self) -> str:
        return self.lead.property_type

    @property
    def property_name(self) -> str | None:
        return self.lead.property_name

    @property
    def is_collapsed(self) -> bool:
        return len(self.notes) > 1

    @property
    def pari_passu_incomplete(self) -> bool:
        return len(self.notes) == 1 and self.lead.is_pari_passu

    def _first(self, attr: str):
        for n in self.notes:
            v = getattr(n, attr)
            if v is not None:
                return v
        return None

    @property
    def noi(self) -> float | None:
        return self._first("noi_recent")

    @property
    def dscr(self) -> float | None:
        return self._first("dscr")

    @property
    def valuation_recent(self) -> float | None:
        return self._first("most_recent_valuation")

    @property
    def valuation_securitization(self) -> float | None:
        return self._first("valuation_securitization")

    @property
    def refi_date(self) -> dt.date | None:
        return self.lead.refi_date

    @property
    def as_of(self) -> dt.date | None:
        return self._first("reporting_period_end")


def build_exposures(loans: Iterable[Loan]) -> list[Exposure]:
    """Collapse pari passu notes of one loan found in different trusts into one exposure.

    Zero- or None-balance notes (paid off, liquidated) are dropped. Notes are matched only
    across *different* trusts; a fingerprint shared inside one trust is left unmerged.
    """
    active = [l for l in loans if (l.current_balance or 0.0) > 0]
    groups: dict[str, list[Loan]] = defaultdict(list)
    singles: list[Loan] = []
    for l in active:
        fp = fingerprint(l)
        if fp is None:
            singles.append(l)
        else:
            groups[fp].append(l)
    out: list[Exposure] = []
    for fp, notes in groups.items():
        trusts = [n.trust for n in notes]
        if len(notes) > 1 and len(set(trusts)) == len(trusts):
            notes = sorted(notes, key=lambda n: (-(n.current_balance or 0.0), n.trust or "", n.asset_number))
            exp = Exposure(key=fp, notes=notes)
            for attr in ("noi_recent", "most_recent_valuation", "valuation_securitization", "dscr"):
                vals = {getattr(n, attr) for n in notes if getattr(n, attr) is not None}
                if len(vals) > 1:
                    exp.conflicts.append(f"{attr} differs across notes; the largest note's value is used")
            out.append(exp)
        else:
            singles.extend(notes)
    for l in singles:
        out.append(Exposure(key=f"{l.trust or '?'}:{l.asset_number}", notes=[l]))
    out.sort(key=lambda e: (e.trusts[0], e.lead.asset_number))
    return out


# ---------------------------------------------------------------- debt yield and the refi test


def debt_yield(exp: Exposure) -> float | None:
    if exp.pari_passu_incomplete or exp.noi is None or exp.balance <= 0:
        return None
    return round(exp.noi / exp.balance, _ROUND)


def refi_dscr(exp: Exposure, a: RefiAssumptions) -> float | None:
    if exp.pari_passu_incomplete or exp.noi is None or exp.balance <= 0:
        return None
    return round(exp.noi / (exp.balance * a.constant), _ROUND)


def ltv(exp: Exposure) -> float | None:
    v = exp.valuation_recent
    if exp.pari_passu_incomplete or v is None or v <= 0 or exp.balance <= 0:
        return None
    return round(exp.balance / v, _ROUND)


def refi_test(exp: Exposure, a: RefiAssumptions = RefiAssumptions()) -> dict:
    dscr_v, dy_v, ltv_v = refi_dscr(exp, a), debt_yield(exp), ltv(exp)
    legs = {
        "dscr": None if dscr_v is None else dscr_v >= a.min_dscr,
        "debt_yield": None if dy_v is None else dy_v >= a.min_debt_yield,
        "ltv": None if ltv_v is None else ltv_v <= a.max_ltv,
    }
    if exp.pari_passu_incomplete:
        verdict = "incomplete"
    elif any(v is False for v in legs.values()):
        verdict = "fail"
    elif all(v is True for v in legs.values()):
        verdict = "pass"
    else:
        verdict = "unknown"
    return {
        "dscr_refi": dscr_v,
        "debt_yield": dy_v,
        "ltv": ltv_v,
        "legs": legs,  # True = passes, False = fails, None = not reported
        "verdict": verdict,
        "fails_all": all(v is False for v in legs.values()),
    }


def in_refi_window(exp: Exposure, a: RefiAssumptions) -> bool:
    d = exp.refi_date
    return d is not None and d.year <= a.horizon_end and exp.balance > 0


def year_bucket(exp: Exposure, a: RefiAssumptions, first_year: int = 2026) -> str:
    y = exp.refi_date.year  # type: ignore[union-attr]
    return f"≤ {first_year}" if y <= first_year else str(y)


def _blank_refi_group() -> dict:
    return {
        "count": 0,
        "balance": 0.0,
        "legs": {k: {"fail_balance": 0.0, "reported_balance": 0.0} for k in LEGS},
        "fail_any_balance": 0.0,
        "fail_all_balance": 0.0,
        "pass_balance": 0.0,
        "unknown_balance": 0.0,
        "incomplete_balance": 0.0,
        "io_balance": 0.0,
        "ltv_pass_on_issuance_value_balance": 0.0,
    }


def _finish_refi_group(g: dict) -> dict:
    b = g["balance"]
    share = (lambda x: x / b if b else None)
    for leg in g["legs"].values():
        leg["fail_share"] = share(leg["fail_balance"])
        leg["reported_share"] = share(leg["reported_balance"])
    for k in ("fail_any", "fail_all", "pass", "unknown", "incomplete", "io"):
        g[f"{k}_share"] = share(g[f"{k}_balance"])
    return g


def refi_summary(exposures: Iterable[Exposure], a: RefiAssumptions = RefiAssumptions()) -> dict:
    """Fail shares of the balance due to refinance by ``a.horizon_end``: by leg, office vs other, by year."""
    groups: dict[str, dict] = {k: _blank_refi_group() for k in ("all", "office", "other")}
    by_year: dict[str, dict[str, dict]] = defaultdict(lambda: {k: _blank_refi_group() for k in ("office", "other")})
    rows = []
    for exp in exposures:
        if not in_refi_window(exp, a):
            continue
        t = refi_test(exp, a)
        side = "office" if exp.is_office else "other"
        targets = [groups["all"], groups[side], by_year[year_bucket(exp, a)][side]]
        bal = exp.balance
        for g in targets:
            g["count"] += 1
            g["balance"] += bal
            for leg, ok in t["legs"].items():
                if ok is not None:
                    g["legs"][leg]["reported_balance"] += bal
                if ok is False:
                    g["legs"][leg]["fail_balance"] += bal
            if t["verdict"] == "fail":
                g["fail_any_balance"] += bal
            elif t["verdict"] == "pass":
                g["pass_balance"] += bal
            elif t["verdict"] == "incomplete":
                g["incomplete_balance"] += bal
            else:
                g["unknown_balance"] += bal
            if t["fails_all"]:
                g["fail_all_balance"] += bal
            if exp.lead.interest_only:
                g["io_balance"] += bal
            if t["legs"]["ltv"] is True and reappraisal_status(exp) != "re-appraised":
                g["ltv_pass_on_issuance_value_balance"] += bal
        rows.append({"exposure": exp, "test": t})
    return {
        "assumptions": a,
        "groups": {k: _finish_refi_group(g) for k, g in groups.items()},
        "by_year": {
            y: {s: _finish_refi_group(g) for s, g in by_year[y].items()}
            for y in sorted(by_year, key=lambda k: (not k.startswith("\u2264"), k))
        },
        "rows": rows,
    }


def debt_yield_summary(exposures: Iterable[Exposure]) -> dict:
    """Value-weighted debt yield and bucket shares, all / office / other."""
    out = {}
    exps = list(exposures)
    for name, subset in (
        ("all", exps),
        ("office", [e for e in exps if e.is_office]),
        ("other", [e for e in exps if not e.is_office]),
    ):
        noi = bal = 0.0
        buckets = {label: 0.0 for label, _, _ in DY_BUCKETS}
        missing = 0
        for e in subset:
            dy = debt_yield(e)
            if dy is None:
                missing += 1
                continue
            noi += e.noi  # type: ignore[operator]
            bal += e.balance
            for label, lo, hi in DY_BUCKETS:
                if (lo is None or dy >= lo) and (hi is None or dy < hi):
                    buckets[label] += e.balance
        out[name] = {
            "debt_yield": noi / bal if bal else None,
            "reported_balance": bal,
            "exposures_missing": missing,
            "buckets": {k: {"balance": v, "share": v / bal if bal else None} for k, v in buckets.items()},
        }
    return out


# ---------------------------------------------------------------- staleness


def dscr_age_months(exp: Exposure) -> float | None:
    fin, as_of = exp._first("financials_end_date"), exp.as_of
    if fin is None or as_of is None:
        return None
    return months_between(fin, as_of)


def dscr_age_bucket(exp: Exposure) -> str:
    m = dscr_age_months(exp)
    if m is None:
        return DSCR_AGE_BUCKETS[3]
    if m <= FRESH_DSCR_MONTHS:
        return DSCR_AGE_BUCKETS[0]
    if m <= STALE_DSCR_MONTHS:
        return DSCR_AGE_BUCKETS[1]
    return DSCR_AGE_BUCKETS[2]


def reappraisal_status(exp: Exposure) -> str:
    vd, vsd = exp._first("valuation_date"), exp._first("valuation_securitization_date")
    if vd is None or vsd is None:
        return "unknown"
    return "re-appraised" if vd > vsd else "not re-appraised"


def valuation_age_months(exp: Exposure) -> float | None:
    vd = exp._first("valuation_date")
    if vd is None or exp.as_of is None:
        return None
    return months_between(vd, exp.as_of)


def _median(xs: list[float]) -> float | None:
    if not xs:
        return None
    s = sorted(xs)
    m = len(s) // 2
    return s[m] if len(s) % 2 else (s[m - 1] + s[m]) / 2


def staleness_summary(exposures: Iterable[Exposure]) -> dict:
    exps = list(exposures)
    total = sum(e.balance for e in exps)
    dscr_rows = {}
    for b in DSCR_AGE_BUCKETS:
        sub = [e for e in exps if dscr_age_bucket(e) == b]
        bal = sum(e.balance for e in sub)
        num = den = 0.0
        for e in sub:
            if e.dscr is not None:
                num += e.dscr * e.balance
                den += e.balance
        dscr_rows[b] = {
            "count": len(sub),
            "balance": bal,
            "share": bal / total if total else None,
            "wtd_dscr": num / den if den else None,
        }
    ages = [m for m in (dscr_age_months(e) for e in exps) if m is not None]
    val_rows = {}
    for g in REAPPRAISAL_GROUPS:
        sub = [e for e in exps if reappraisal_status(e) == g]
        sec = rec = 0.0
        pairs = 0
        for e in sub:
            s, r = e.valuation_securitization, e.valuation_recent
            if s is not None and r is not None and s > 0:
                sec += s
                rec += r
                pairs += 1
        bal = sum(e.balance for e in sub)
        val_rows[g] = {
            "count": len(sub),
            "balance": bal,
            "share": bal / total if total else None,
            "haircut": (1.0 - rec / sec) if sec else None,
            "valuation_pairs": pairs,
            "median_valuation_age_months": _median(
                [m for m in (valuation_age_months(e) for e in sub) if m is not None]
            ),
        }
    return {
        "total_balance": total,
        "dscr": dscr_rows,
        "median_dscr_age_months": _median(ages),
        "stale_dscr_share": dscr_rows[DSCR_AGE_BUCKETS[2]]["share"],
        "valuation": val_rows,
    }


# ---------------------------------------------------------------- modifications and extensions


def modification_summary(exposures: Iterable[Exposure]) -> dict:
    exps = list(exposures)
    by_code: dict[str, dict] = {}
    for e in exps:
        code = e._first("modification_code")
        if code is None:
            continue
        label = MODIFICATION_LABELS.get(code, f"Code {code}")
        row = by_code.setdefault(label, {"code": code, "count": 0, "balance": 0.0, "office_balance": 0.0})
        row["count"] += 1
        row["balance"] += e.balance
        if e.is_office:
            row["office_balance"] += e.balance

    def tally(pred) -> dict:
        sub = [e for e in exps if pred(e)]
        return {
            "count": len(sub),
            "balance": sum(e.balance for e in sub),
            "office_count": sum(1 for e in sub if e.is_office),
            "assets": [e.lead.asset_number for e in sub],
        }

    return {
        "by_type": dict(sorted(by_code.items(), key=lambda kv: kv[1]["code"].zfill(3))),
        "modified": tally(lambda e: any(n.is_modified for n in e.notes)),
        "extended": tally(lambda e: any(n.is_extended for n in e.notes)),
        "matured_outstanding": tally(lambda e: e.lead.matured_outstanding),
        "ard": tally(lambda e: e.lead.ard_date is not None),
    }


# ---------------------------------------------------------------- dedupe report


def dedupe_summary(loans: Iterable[Loan], exposures: list[Exposure] | None = None) -> dict:
    loans = list(loans)
    exposures = exposures if exposures is not None else build_exposures(loans)
    active = [l for l in loans if (l.current_balance or 0.0) > 0]
    by_trust: dict[str, dict] = {}
    for l in active:
        row = by_trust.setdefault(l.trust or "?", {"notes": 0, "balance": 0.0})
        row["notes"] += 1
        row["balance"] += l.current_balance or 0.0
    return {
        "by_trust": dict(sorted(by_trust.items())),
        "notes": len(active),
        "exposures": len(exposures),
        "balance": sum(e.balance for e in exposures),
        "collapsed": [
            {
                "key": e.key,
                "property": e.property_name,
                "notes": [(n.trust, n.asset_number, n.current_balance) for n in e.notes],
                "balance": e.balance,
                # what a per-trust view would wrongly report: NOI over one note's balance
                "note_only_debt_yield": {
                    n.asset_number: (round(e.noi / n.current_balance, _ROUND) if e.noi is not None and n.current_balance else None)
                    for n in e.notes
                },
                "debt_yield": debt_yield(e),
                "conflicts": e.conflicts,
            }
            for e in exposures
            if e.is_collapsed
        ],
        "incomplete": [
            {"trust": e.lead.trust, "asset": e.lead.asset_number, "property": e.property_name, "balance": e.balance}
            for e in exposures
            if e.pari_passu_incomplete
        ],
    }


def refi_report(loans: Iterable[Loan], a: RefiAssumptions = RefiAssumptions()) -> dict:
    loans = list(loans)
    exps = build_exposures(loans)
    return {
        "assumptions": a,
        "exposures": exps,
        "dedupe": dedupe_summary(loans, exps),
        "refi": refi_summary(exps, a),
        "debt_yield": debt_yield_summary(exps),
        "staleness": staleness_summary(exps),
        "modifications": modification_summary(exps),
        "universe_note": UNIVERSE_NOTE,
    }
