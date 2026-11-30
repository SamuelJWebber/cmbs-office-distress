"""Label-based parser for SEC Form ABS-EE CMBS asset-data XML (Exhibit 102).

Design
------
* **Label-based, namespace-agnostic.** Elements are matched on their *local name*
  (``assetNumber``, ``propertyCity`` ...), never on position or on a namespace URI,
  so a filer that nests property fields one level deeper, or uses a different
  namespace prefix, still parses.
* **One loan per ``<assets>`` element.** Each loan's subtree is walked in document
  order and the *first* occurrence of each label wins. A loan backed by several
  ``<property>`` blocks therefore reports the first property's city / state / type and valuation (NOI is the exception: it is summed over every block)
  (the property count is kept so callers can see it happened).
* **Nothing is invented.** A missing or blank label yields ``None``; analytics treat
  ``None`` as "not reported", never as zero.

Evidence: the primary labels below are fixture-proven (tests/fixtures/). Whether
every label matches what live EX-102 filings use is **unverified** until a real
filing is downloaded and inspected; the alternate labels in ``FIELD_LABELS`` are
likewise unverified guesses and are tried only after the primary label.
"""

from __future__ import annotations

import datetime as dt
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Iterable

# canonical field -> labels tried in order (first is primary / fixture-proven)
FIELD_LABELS: dict[str, tuple[str, ...]] = {
    "asset_number": ("assetNumber",),
    "reporting_period_end": ("reportingPeriodEndDate",),
    "property_name": ("propertyName",),
    "property_type_code": ("propertyTypeCode",),
    "property_city": ("propertyCity",),
    "property_state": ("propertyState",),
    "valuation_securitization": ("valuationSecuritizationAmount",),
    "most_recent_valuation": ("mostRecentValuationAmount",),
    "dscr": ("mostRecentDebtServiceCoverageNetOperatingIncomePercentage",),
    "occupancy": ("mostRecentPhysicalOccupancyPercentage",),
    "special_servicer_transfer_date": (
        "specialServicerTransferDate",
        "mostRecentSpecialServicerTransferDate",  # unverified alternate
    ),
    "maturity_date": ("maturityDate",),
    "current_balance": (
        "currentEndingScheduledBalanceAmount",
        "reportPeriodEndScheduledLoanBalanceAmount",  # unverified alternate
    ),
    "realized_loss": ("realizedLossToTrustAmount",),
    "origination_date": (
        "originationDate",
        "loanOriginationDate",  # unverified alternate
    ),
    "payment_status_code": (
        "paymentStatusLoanCode",
        "loanPaymentStatusCode",  # unverified alternate
    ),
    # --- v0.4 refinance-risk fields. Every label below is UNVERIFIED: written from the
    # SEC ABS-EE CMBS technical specification as remembered, fixture-proven only.
    "note_rate": (
        "reportPeriodInterestRatePercentage",
        "interestRateSecuritizationPercentage",  # unverified alternate (rate at issuance)
    ),
    "interest_only": ("interestOnlyIndicator",),
    "financials_end_date": ("mostRecentFinancialsEndDate",),
    "valuation_date": ("mostRecentValuationDate",),
    "valuation_securitization_date": ("valuationSecuritizationDate",),
    "modification_code": ("modificationCode",),
    "modification_date": ("lastModificationDate",),
    "post_modification_maturity_date": ("postModificationMaturityDate",),
    "ard_date": ("hyperAmortizingDate",),
    "loan_structure_code": ("loanStructureCode",),
}

# Property-level amounts that are SUMMED over every <property> block of a loan (a loan's
# NOI is the sum of its properties' NOI). If any block of a multi-property loan lacks the
# value, the loan-level total is None (a partial sum would understate it). Unverified labels.
SUMMED_PROPERTY_LABELS: dict[str, tuple[str, ...]] = {
    "noi_recent": ("mostRecentNetOperatingIncomeAmount",),
    "noi_securitization": ("netOperatingIncomeSecuritizationAmount",),
}

# CREFC / ABS-EE modificationCode -> label (unverified: from the code list as remembered)
MODIFICATION_LABELS: dict[str, str] = {
    "1": "Maturity date extension",
    "2": "Amortization change",
    "3": "Principal write-off",
    "4": "Blank / not used",
    "5": "Temporary rate reduction",
    "6": "Capitalization of interest",
    "7": "Capitalization of taxes",
    "8": "Other",
    "9": "Combination",
    "10": "Forbearance",
}
EXTENSION_MODIFICATION_CODES: frozenset[str] = frozenset({"1"})

# loanStructureCode values read as "this note is one pari passu piece of a larger whole
# loan" (unverified guess at the code list; the fixtures use "PP").
PARI_PASSU_CODES: frozenset[str] = frozenset({"PP"})

_TRUE = {"TRUE", "Y", "YES", "1"}
_FALSE = {"FALSE", "N", "NO", "0"}

ASSET_ELEMENT = "assets"
PROPERTY_ELEMENT = "property"

# SEC Form ABS-EE / CREFC paymentStatusLoanCode -> display label
PAYMENT_STATUS_LABELS: dict[str, str] = {
    "0": "Current",
    "A": "Not Yet Due",
    "B": "Late (<30d)",
    "1": "30-59d Delinquent",
    "2": "60-89d Delinquent",
    "3": "90+d Delinquent",
    "4": "Performing Matured Balloon",
    "5": "Non-Performing Matured Balloon",
    "6": "121+d Delinquent",
}

# Codes indicating 30+ days delinquent or non-performing matured balloon
DELINQUENT_PAYMENT_CODES: frozenset[str] = frozenset({"1", "2", "3", "5", "6"})

# Monotonic severity ordering for delinquency roll analysis
PAYMENT_STATUS_SEVERITY: dict[str, int] = {
    "A": 0,
    "0": 0,
    "B": 1,
    "4": 1,
    "1": 2,
    "2": 3,
    "3": 4,
    "5": 5,
    "6": 6,
}

# ABS-EE CMBS property type codes -> display label
PROPERTY_TYPES: dict[str, str] = {
    "OF": "Office",
    "RT": "Retail",
    "MF": "Multifamily",
    "IN": "Industrial",
    "LO": "Lodging",
    "MU": "Mixed Use",
    "WH": "Warehouse",
    "SS": "Self Storage",
    "HC": "Healthcare",
    "MH": "Manufactured Housing",
    "CH": "Cooperative Housing",
    "OT": "Other",
}

# (city upper, state upper) -> metro. Anything not listed falls into "Other".
METROS: dict[tuple[str, str], str] = {
    **{(c, "NY"): "New York" for c in ("NEW YORK", "MANHATTAN", "BROOKLYN", "QUEENS", "BRONX", "STATEN ISLAND")},
    **{(c, "CA"): "San Francisco" for c in ("SAN FRANCISCO", "OAKLAND", "SOUTH SAN FRANCISCO", "BERKELEY")},
    **{(c, "IL"): "Chicago" for c in ("CHICAGO", "EVANSTON", "OAK BROOK", "SCHAUMBURG")},
    **{(c, "TX"): "Dallas" for c in ("DALLAS", "FORT WORTH", "PLANO", "IRVING", "ARLINGTON", "FRISCO")},
    **{(c, "MA"): "Boston" for c in ("BOSTON", "CAMBRIDGE", "SOMERVILLE", "WALTHAM")},
}
OTHER_METRO = "Other"

_DATE_FORMATS = ("%Y-%m-%d", "%m-%d-%Y", "%m/%d/%Y", "%Y%m%d")
_MONTH_FORMATS = ("%m/%Y", "%m-%Y", "%Y-%m")


@dataclass(frozen=True)
class Loan:
    asset_number: str
    property_name: str | None
    property_type_code: str | None
    property_type: str
    property_city: str | None
    property_state: str | None
    metro: str
    valuation_securitization: float | None
    most_recent_valuation: float | None
    dscr: float | None
    occupancy: float | None  # always a 0-1 fraction after normalisation
    special_servicer_transfer_date: dt.date | None
    maturity_date: dt.date | None
    current_balance: float | None
    realized_loss: float | None
    reporting_period_end: dt.date | None
    property_count: int = 1
    origination_date: dt.date | None = None
    payment_status_code: str | None = None
    # v0.4 refinance-risk fields (labels unverified; all default to None = not reported)
    noi_recent: float | None = None
    noi_securitization: float | None = None
    note_rate: float | None = None  # decimal fraction (0.045), after normalisation
    interest_only: bool | None = None
    financials_end_date: dt.date | None = None
    valuation_date: dt.date | None = None
    valuation_securitization_date: dt.date | None = None
    modification_code: str | None = None
    modification_date: dt.date | None = None
    post_modification_maturity_date: dt.date | None = None
    ard_date: dt.date | None = None
    loan_structure_code: str | None = None
    trust: str | None = None  # which loaded file (trust) the note came from

    @property
    def is_pari_passu(self) -> bool:
        return self.loan_structure_code in PARI_PASSU_CODES

    @property
    def is_modified(self) -> bool:
        return self.modification_code is not None

    @property
    def is_extended(self) -> bool:
        if self.modification_code in EXTENSION_MODIFICATION_CODES:
            return True
        return (
            self.post_modification_maturity_date is not None
            and self.maturity_date is not None
            and self.post_modification_maturity_date > self.maturity_date
        )

    @property
    def effective_maturity_date(self) -> dt.date | None:
        """Final maturity after any reported extension (post-modification maturity if later)."""
        m, pm = self.maturity_date, self.post_modification_maturity_date
        if pm is not None and (m is None or pm > m):
            return pm
        return m

    @property
    def refi_date(self) -> dt.date | None:
        """When the loan must refinance: the ARD if reported and earlier, else effective maturity."""
        m = self.effective_maturity_date
        if self.ard_date is not None and (m is None or self.ard_date < m):
            return self.ard_date
        return m

    @property
    def matured_outstanding(self) -> bool:
        """Past its (effective) maturity date at the reporting date and still carrying balance."""
        m = self.effective_maturity_date
        return (
            m is not None
            and self.reporting_period_end is not None
            and m < self.reporting_period_end
            and (self.current_balance or 0.0) > 0
        )

    @property
    def in_special_servicing(self) -> bool:
        return self.special_servicer_transfer_date is not None

    @property
    def is_office(self) -> bool:
        return self.property_type_code == "OF"

    @property
    def is_delinquent(self) -> bool:
        return self.payment_status_code in DELINQUENT_PAYMENT_CODES

    @property
    def payment_status(self) -> str:
        if self.payment_status_code is None:
            return "Unknown"
        return PAYMENT_STATUS_LABELS.get(
            self.payment_status_code, f"Code {self.payment_status_code}"
        )

    @property
    def vintage_year(self) -> int | None:
        return self.origination_date.year if self.origination_date else None

    @property
    def maturity_year(self) -> int | None:
        return self.maturity_date.year if self.maturity_date else None


@dataclass
class ParseResult:
    loans: list[Loan]
    source: str
    notes: list[str] = field(default_factory=list)

    @property
    def as_of(self) -> dt.date | None:
        dates = [l.reporting_period_end for l in self.loans if l.reporting_period_end]
        return max(dates) if dates else None


def local_name(tag: str) -> str:
    """``{namespace}assetNumber`` -> ``assetNumber``."""
    return tag.rsplit("}", 1)[-1] if isinstance(tag, str) else ""


def parse_number(text: str | None) -> float | None:
    if text is None:
        return None
    t = text.strip().replace(",", "").replace("$", "")
    if not t:
        return None
    try:
        return float(t)
    except ValueError:
        return None


def parse_date(text: str | None) -> dt.date | None:
    """Accept ISO, MM-DD-YYYY, MM/DD/YYYY, YYYYMMDD; month-only forms resolve to day 1."""
    if text is None:
        return None
    t = text.strip()
    if not t:
        return None
    for fmt in _DATE_FORMATS:
        try:
            return dt.datetime.strptime(t, fmt).date()
        except ValueError:
            pass
    for fmt in _MONTH_FORMATS:
        try:
            return dt.datetime.strptime(t, fmt).date().replace(day=1)
        except ValueError:
            pass
    return None


def normalise_occupancy(value: float | None) -> tuple[float | None, bool]:
    """Return (fraction, was_rescaled).

    Filers may report 0.92 or 92.0. Values above 1.5 are treated as percent-of-100
    and divided by 100. This threshold is a heuristic (fixture-proven only).
    """
    if value is None:
        return None, False
    if value > 1.5:
        return value / 100.0, True
    return value, False


def normalise_rate(value: float | None) -> tuple[float | None, bool]:
    """Return (decimal rate, was_rescaled). Values >= 1 are read as percent (4.5 -> 0.045).

    Heuristic, fixture-proven only: a real coupon below 1% written as a percent would be misread.
    """
    if value is None:
        return None, False
    if value >= 1.0:
        return value / 100.0, True
    return value, False


def parse_bool(text: str | None) -> bool | None:
    if text is None:
        return None
    t = text.strip().upper()
    if t in _TRUE:
        return True
    if t in _FALSE:
        return False
    return None


def metro_for(city: str | None, state: str | None) -> str:
    if not city or not state:
        return OTHER_METRO
    return METROS.get((city.strip().upper(), state.strip().upper()), OTHER_METRO)


def _first_texts(asset: ET.Element) -> tuple[dict[str, str], int]:
    wanted = {label for labels in FIELD_LABELS.values() for label in labels}
    found: dict[str, str] = {}
    props = 0
    for el in asset.iter():
        name = local_name(el.tag)
        if name == PROPERTY_ELEMENT:
            props += 1
        if name in wanted and name not in found and el.text is not None and el.text.strip():
            found[name] = el.text.strip()
    return found, props


def _summed_property_value(asset: ET.Element, labels: tuple[str, ...]) -> tuple[float | None, bool]:
    """Sum a property-level amount over every <property> block. Returns (total, partial).

    A loan with no <property> blocks is read from the asset subtree directly. If some
    blocks report the value and others do not, the total is None and ``partial`` is True.
    """
    blocks = [el for el in asset.iter() if local_name(el.tag) == PROPERTY_ELEMENT] or [asset]
    values: list[float | None] = []
    for block in blocks:
        v = None
        for label in labels:
            for el in block.iter():
                if local_name(el.tag) == label:
                    v = parse_number(el.text)
                    if v is not None:
                        break
            if v is not None:
                break
        values.append(v)
    reported = [v for v in values if v is not None]
    if not reported:
        return None, False
    if len(reported) < len(values):
        return None, True
    return sum(reported), False


def _pick(found: dict[str, str], key: str) -> str | None:
    for label in FIELD_LABELS[key]:
        if label in found:
            return found[label]
    return None


def parse_asset(asset: ET.Element, index: int, notes: list[str]) -> Loan:
    found, props = _first_texts(asset)
    asset_number = _pick(found, "asset_number") or f"row-{index + 1}"
    code = _pick(found, "property_type_code")
    code = code.upper() if code else None
    if code and code not in PROPERTY_TYPES:
        notes.append(f"{asset_number}: unknown propertyTypeCode {code!r} -> Other")
    ptype = PROPERTY_TYPES.get(code, "Other") if code else "Unknown"
    occ, rescaled = normalise_occupancy(parse_number(_pick(found, "occupancy")))
    if rescaled:
        notes.append(f"{asset_number}: occupancy reported on a 0-100 scale, rescaled to a fraction")
    if props > 1:
        notes.append(f"{asset_number}: {props} property blocks; first property's fields used (NOI summed over all blocks)")
    city = _pick(found, "property_city")
    state = _pick(found, "property_state")
    pay_code = _pick(found, "payment_status_code")
    pay_code = pay_code.strip().upper() if pay_code else None
    if pay_code and pay_code not in PAYMENT_STATUS_LABELS:
        notes.append(f"{asset_number}: unknown paymentStatusLoanCode {pay_code!r}")
    summed: dict[str, float | None] = {}
    for key, labels in SUMMED_PROPERTY_LABELS.items():
        total, partial = _summed_property_value(asset, labels)
        if partial:
            notes.append(f"{asset_number}: {labels[0]} missing on some property blocks; {key} left None")
        summed[key] = total
    rate, rate_rescaled = normalise_rate(parse_number(_pick(found, "note_rate")))
    if rate_rescaled:
        notes.append(f"{asset_number}: note rate reported as a percent, rescaled to a decimal")
    io_text = _pick(found, "interest_only")
    io = parse_bool(io_text)
    if io_text is not None and io is None:
        notes.append(f"{asset_number}: unreadable interestOnlyIndicator {io_text!r}")
    mod_code = _pick(found, "modification_code")
    mod_code = mod_code.strip().upper() if mod_code else None
    if mod_code and mod_code not in MODIFICATION_LABELS:
        notes.append(f"{asset_number}: unknown modificationCode {mod_code!r}")
    structure = _pick(found, "loan_structure_code")
    return Loan(
        asset_number=asset_number,
        property_name=_pick(found, "property_name"),
        property_type_code=code,
        property_type=ptype,
        property_city=city,
        property_state=state.upper() if state else None,
        metro=metro_for(city, state),
        valuation_securitization=parse_number(_pick(found, "valuation_securitization")),
        most_recent_valuation=parse_number(_pick(found, "most_recent_valuation")),
        dscr=parse_number(_pick(found, "dscr")),
        occupancy=occ,
        special_servicer_transfer_date=parse_date(_pick(found, "special_servicer_transfer_date")),
        maturity_date=parse_date(_pick(found, "maturity_date")),
        current_balance=parse_number(_pick(found, "current_balance")),
        realized_loss=parse_number(_pick(found, "realized_loss")),
        reporting_period_end=parse_date(_pick(found, "reporting_period_end")),
        property_count=max(props, 1),
        origination_date=parse_date(_pick(found, "origination_date")),
        payment_status_code=pay_code,
        noi_recent=summed["noi_recent"],
        noi_securitization=summed["noi_securitization"],
        note_rate=rate,
        interest_only=io,
        financials_end_date=parse_date(_pick(found, "financials_end_date")),
        valuation_date=parse_date(_pick(found, "valuation_date")),
        valuation_securitization_date=parse_date(_pick(found, "valuation_securitization_date")),
        modification_code=mod_code,
        modification_date=parse_date(_pick(found, "modification_date")),
        post_modification_maturity_date=parse_date(_pick(found, "post_modification_maturity_date")),
        ard_date=parse_date(_pick(found, "ard_date")),
        loan_structure_code=structure.strip().upper() if structure else None,
    )


def iter_assets(root: ET.Element) -> Iterable[ET.Element]:
    for el in root.iter():
        if local_name(el.tag) == ASSET_ELEMENT:
            yield el


def parse_xml_bytes(data: bytes, source: str = "<bytes>") -> ParseResult:
    # xml.etree does not fetch external entities; DTDs are rejected outright to be safe.
    if b"<!DOCTYPE" in data[:2048].upper() or b"<!ENTITY" in data.upper():
        raise ValueError(f"{source}: DOCTYPE/ENTITY declarations are not accepted")
    root = ET.fromstring(data)
    notes: list[str] = []
    loans = [parse_asset(a, i, notes) for i, a in enumerate(iter_assets(root))]
    if not loans:
        notes.append(f"{source}: no <{ASSET_ELEMENT}> elements found")
    return ParseResult(loans=loans, source=source, notes=notes)


def parse_file(path: str | Path) -> ParseResult:
    p = Path(path)
    r = parse_xml_bytes(p.read_bytes(), source=p.name)
    r.loans = [replace(l, trust=p.stem) for l in r.loans]
    return r


def parse_files(paths: Iterable[str | Path]) -> ParseResult:
    loans: list[Loan] = []
    notes: list[str] = []
    names: list[str] = []
    for path in paths:
        r = parse_file(path)
        loans.extend(r.loans)
        notes.extend(r.notes)
        names.append(r.source)
    return ParseResult(loans=loans, source=", ".join(names), notes=notes)
