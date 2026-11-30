"""HTML for the "Refinance risk at maturity" section (static tables, no external assets).

Kept apart from render.py so the v0.2 page code is untouched apart from the call site, the
KPI staleness notes and the evidence rows.
"""

from __future__ import annotations

import html

from .refi import (
    DSCR_AGE_BUCKETS,
    LEG_LABELS,
    LEGS,
    REAPPRAISAL_GROUPS,
    dscr_age_months,
    reappraisal_status,
)


def _esc(v: object) -> str:
    return html.escape("" if v is None else str(v), quote=True)


def _money(v: float | None) -> str:
    if v is None:
        return "—"
    a = abs(v)
    if a >= 1e9:
        return f"${v / 1e9:.2f}B"
    if a >= 1e6:
        return f"${v / 1e6:.1f}M"
    if a >= 1e3:
        return f"${v / 1e3:.0f}K"
    return f"${v:,.0f}"


def _pct(v: float | None, digits: int = 1) -> str:
    return "—" if v is None else f"{v * 100:.{digits}f}%"


def _x(v: float | None) -> str:
    return "—" if v is None else f"{v:.2f}x"


def _months(v: float | None) -> str:
    return "—" if v is None else f"{v:.1f} mo"


def _bar(share: float | None, color: str) -> str:
    w = 0.0 if share is None else max(0.0, min(1.0, share)) * 100
    return (
        f'<span class="rbar"><span style="width:{w:.1f}%;background:{color}"></span></span>'
        f"<span class=\"rv\">{_esc(_pct(share))}</span>"
    )


def _short_trust(name: str | None) -> str:
    return _esc(name or "?")


CSS_REFI = (
    ".rbar{display:inline-block;width:110px;height:10px;background:#eef2f6;border-radius:3px;vertical-align:middle;margin-right:6px}"
    ".rbar span{display:block;height:10px;border-radius:3px}.rv{font-variant-numeric:tabular-nums}"
    ".assume{background:#fff8e6;border:1px solid #f0d48a;border-radius:10px;padding:10px 14px;font-size:13.5px;margin:8px 0}"
    ".stale{color:#8a5a00;font-size:12.5px}.verdict-fail{color:#b5452b;font-weight:600}.verdict-pass{color:#2f7d5b;font-weight:600}"
    ".verdict-unknown,.verdict-incomplete{color:#5b6b7c;font-weight:600}"
    "#refi .data tbody th{text-align:left;font-weight:600}"
    ".grid2{grid-template-columns:repeat(auto-fit,minmax(min(460px,100%),1fr))}.grid2>*,.grid3>*{min-width:0}"
)

OFFICE = "#1f3a5f"
OTHER = "#9fb3c8"


def leg_table(groups: dict) -> str:
    of, ot = groups["office"], groups["other"]
    rows = []
    for leg in LEGS:
        rows.append(
            f"<tr><th>Fails: {_esc(LEG_LABELS[leg])}</th>"
            f"<td>{_bar(of['legs'][leg]['fail_share'], OFFICE)}</td><td class=\"n\">{_esc(_pct(of['legs'][leg]['reported_share']))}</td>"
            f"<td>{_bar(ot['legs'][leg]['fail_share'], OTHER)}</td><td class=\"n\">{_esc(_pct(ot['legs'][leg]['reported_share']))}</td></tr>"
        )
    for key, label in (
        ("fail_any", "Fails at least one leg (cannot refinance at these terms)"),
        ("fail_all", "Fails all three legs"),
        ("pass", "Passes all three legs"),
        ("unknown", "Not enough data to decide"),
        ("incomplete", "Lone pari passu note (whole loan unknown)"),
    ):
        rows.append(
            f"<tr><th>{_esc(label)}</th><td>{_bar(of[f'{key}_share'], OFFICE)}</td><td></td>"
            f"<td>{_bar(ot[f'{key}_share'], OTHER)}</td><td></td></tr>"
        )
    return (
        '<div class="tablewrap"><table class="data"><thead><tr><th>Share of balance due to refinance by the horizon</th>'
        f"<th>Office ({_esc(_money(of['balance']))}, {of['count']} loans)</th><th class=\"n\">reported</th>"
        f"<th>Other types ({_esc(_money(ot['balance']))}, {ot['count']} loans)</th><th class=\"n\">reported</th></tr></thead>"
        f"<tbody>{''.join(rows)}</tbody></table></div>"
    )


def year_table(by_year: dict) -> str:
    rows = []
    for y, sides in by_year.items():
        cells = []
        for side, color in (("office", OFFICE), ("other", OTHER)):
            g = sides[side]
            cells.append(
                f"<td class=\"n\">{_esc(_money(g['balance']))}</td><td class=\"n\">{g['count']}</td>"
                f"<td>{_bar(g['fail_any_share'], color)}</td>"
            )
        rows.append(f"<tr><th>{_esc(y)}</th>{''.join(cells)}</tr>")
    return (
        '<div class="tablewrap"><table class="data"><thead><tr><th>Refinance year</th>'
        '<th class="n">Office balance</th><th class="n">loans</th><th>Office: fails a leg</th>'
        '<th class="n">Other balance</th><th class="n">loans</th><th>Other: fails a leg</th></tr></thead>'
        f"<tbody>{''.join(rows)}</tbody></table></div>"
    )


def debt_yield_table(dy: dict) -> str:
    labels = list(dy["all"]["buckets"])
    head = "".join(f"<th>{_esc(b)}</th>" for b in labels)
    rows = []
    for name, label, color in (("office", "Office", OFFICE), ("other", "Other types", OTHER), ("all", "All", OTHER)):
        g = dy[name]
        cells = "".join(f"<td>{_bar(g['buckets'][b]['share'], color)}</td>" for b in labels)
        rows.append(
            f"<tr><th>{label}</th><td class=\"n\"><b>{_esc(_pct(g['debt_yield'], 2))}</b></td>"
            f"<td class=\"n\">{_esc(_money(g['reported_balance']))}</td>{cells}<td class=\"n\">{g['exposures_missing']}</td></tr>"
        )
    return (
        '<div class="tablewrap"><table class="data"><thead><tr><th></th><th class="n">Debt yield (Σ NOI / Σ balance)</th>'
        f'<th class="n">Balance with NOI</th>{head}<th class="n">Loans without a debt yield</th></tr></thead>'
        f"<tbody>{''.join(rows)}</tbody></table></div>"
    )


def staleness_tables(st: dict) -> str:
    drows = "".join(
        f"<tr><th>{_esc(b)}</th><td class=\"n\">{st['dscr'][b]['count']}</td><td class=\"n\">{_esc(_money(st['dscr'][b]['balance']))}</td>"
        f"<td class=\"n\">{_esc(_pct(st['dscr'][b]['share']))}</td><td class=\"n\">{_esc(_x(st['dscr'][b]['wtd_dscr']))}</td></tr>"
        for b in DSCR_AGE_BUCKETS
    )
    vrows = "".join(
        f"<tr><th>{_esc(g)}</th><td class=\"n\">{st['valuation'][g]['count']}</td><td class=\"n\">{_esc(_money(st['valuation'][g]['balance']))}</td>"
        f"<td class=\"n\"><b>{_esc(_pct(st['valuation'][g]['haircut']))}</b></td>"
        f"<td class=\"n\">{_esc(_months(st['valuation'][g]['median_valuation_age_months']))}</td></tr>"
        for g in REAPPRAISAL_GROUPS
    )
    return (
        '<div class="grid2"><div class="card"><h3>How old is the DSCR?</h3>'
        '<div class="tablewrap"><table class="data"><thead><tr><th>Financials age at the reporting date</th><th class="n">loans</th>'
        '<th class="n">balance</th><th class="n">share</th><th class="n">wtd DSCR</th></tr></thead>'
        f"<tbody>{drows}</tbody></table></div>"
        f"<p class=\"cap\">Age = reporting date − <code>mostRecentFinancialsEndDate</code>. Median {_esc(_months(st['median_dscr_age_months']))}. "
        "A DSCR older than 18 months describes the building before the latest leasing and rate news; read it as history.</p></div>"
        '<div class="card"><h3>Appraisal haircut, split by re-appraisal</h3>'
        '<div class="tablewrap"><table class="data"><thead><tr><th>Valuation status</th><th class="n">loans</th><th class="n">balance</th>'
        '<th class="n">haircut</th><th class="n">median valuation age</th></tr></thead>'
        f"<tbody>{vrows}</tbody></table></div>"
        "<p class=\"cap\">Re-appraised = <code>mostRecentValuationDate</code> after <code>valuationSecuritizationDate</code>. "
        "Servicers re-appraise mostly loans already in trouble, so a loan never re-appraised shows a 0% haircut by construction. "
        "The groups are never pooled into one haircut figure here: a pooled number is biased toward zero.</p></div></div>"
    )


def modification_table(m: dict) -> str:
    rows = "".join(
        f"<tr><th>{_esc(label)} <span class=\"stale\">(code {_esc(r['code'])})</span></th><td class=\"n\">{r['count']}</td>"
        f"<td class=\"n\">{_esc(_money(r['balance']))}</td><td class=\"n\">{_esc(_money(r['office_balance']))}</td></tr>"
        for label, r in m["by_type"].items()
    ) or '<tr><td colspan="4">No modification codes reported.</td></tr>'
    extra = "".join(
        f"<tr><th>{_esc(label)}</th><td class=\"n\">{m[k]['count']}</td><td class=\"n\">{_esc(_money(m[k]['balance']))}</td>"
        f"<td class=\"n\">{_esc(', '.join(m[k]['assets']) or '—')}</td></tr>"
        for k, label in (
            ("modified", "Any modification"),
            ("extended", "Maturity extended"),
            ("matured_outstanding", "Matured, still outstanding"),
            ("ard", "Has an anticipated repayment date"),
        )
    )
    return (
        '<div class="tablewrap"><table class="data"><thead><tr><th>Modification type</th><th class="n">loans</th><th class="n">balance</th>'
        f'<th class="n">office balance</th></tr></thead><tbody>{rows}</tbody></table></div>'
        '<div class="tablewrap"><table class="data" style="margin-top:10px"><thead><tr><th>Flag</th><th class="n">loans</th><th class="n">balance</th>'
        f"<th class=\"n\">assets</th></tr></thead><tbody>{extra}</tbody></table></div>"
    )


def dedupe_tables(d: dict) -> str:
    trows = "".join(
        f"<tr><th><code>{_short_trust(t)}</code></th><td class=\"n\">{r['notes']}</td><td class=\"n\">{_esc(_money(r['balance']))}</td></tr>"
        for t, r in d["by_trust"].items()
    )
    trows += (
        f"<tr><th>Combined</th><td class=\"n\">{d['notes']} notes → <b>{d['exposures']} loans</b></td>"
        f"<td class=\"n\">{_esc(_money(d['balance']))}</td></tr>"
    )
    crow = []
    for c in d["collapsed"]:
        notes = "; ".join(
            f"{_esc(a)} in <code>{_short_trust(t)}</code> {_esc(_money(b))} (note-only debt yield {_esc(_pct(c['note_only_debt_yield'].get(a), 2))})"
            for t, a, b in c["notes"]
        )
        crow.append(
            f"<tr><th>{_esc(c['property'])}</th><td>{notes}</td><td class=\"n\">{_esc(_money(c['balance']))}</td>"
            f"<td class=\"n\"><b>{_esc(_pct(c['debt_yield'], 2))}</b></td></tr>"
        )
    for i in d["incomplete"]:
        crow.append(
            f"<tr><th>{_esc(i['property'])}</th><td>{_esc(i['asset'])} in <code>{_short_trust(i['trust'])}</code>: pari passu, "
            f"sister notes not loaded</td><td class=\"n\">{_esc(_money(i['balance']))}</td><td class=\"n\">not scored</td></tr>"
        )
    crows = "".join(crow) or '<tr><td colspan="4">No pari passu notes found.</td></tr>'
    return (
        '<div class="grid2"><div class="card"><h3>Trusts loaded</h3><div class="tablewrap"><table class="data"><thead><tr><th>Trust (file)</th>'
        f'<th class="n">active notes</th><th class="n">balance</th></tr></thead><tbody>{trows}</tbody></table></div>'
        '<p class="cap">Dollars add across trusts, because each trust holds a different note. Loan counts and per-loan ratios do not.</p></div>'
        '<div class="card"><h3>Pari passu notes</h3><div class="tablewrap"><table class="data"><thead><tr><th>Property</th><th>Notes</th>'
        f'<th class="n">whole-loan balance loaded</th><th class="n">debt yield</th></tr></thead><tbody>{crows}</tbody></table></div>'
        "<p class=\"cap\">Notes are matched on property name, city, state and maturity date across different trusts "
        "(ABS-EE has no cross-trust loan id). Debt yield on one note's balance overstates it; the exposure uses the sum of loaded notes, "
        "which still overstates it if another note sits in a trust that is not loaded.</p></div></div>"
    )


def exposure_rows(rows: list[dict]) -> str:
    out = []
    for r in rows:
        e, t = r["exposure"], r["test"]
        lead = e.lead
        when = lead.refi_date.isoformat() if lead.refi_date else "—"
        tags = []
        if lead.ard_date is not None and lead.refi_date == lead.ard_date:
            tags.append("ARD")
        if lead.is_extended:
            tags.append("extended")
        if lead.matured_outstanding:
            tags.append("matured")
        if e.is_collapsed:
            tags.append(f"{len(e.notes)} notes")
        tag = f' <span class="stale">{_esc(", ".join(tags))}</span>' if tags else ""
        legs = t["legs"]

        def mark(ok):
            return "" if ok is not False else " ✗"

        age = dscr_age_months(e)
        stale = ' <span class="stale">stale</span>' if age is not None and age > 18 else ""
        out.append(
            f"<tr><td>{_esc(e.property_name)}</td><td>{_esc(e.property_type)}</td><td>{_esc(when)}{tag}</td>"
            f"<td class=\"n\">{_esc(_money(e.balance))}</td><td class=\"n\">{_esc(_money(e.noi))}</td>"
            f"<td class=\"n\">{_esc(_pct(t['debt_yield'], 2))}{mark(legs['debt_yield'])}</td>"
            f"<td class=\"n\">{_esc(_x(t['dscr_refi']))}{mark(legs['dscr'])}</td>"
            f"<td class=\"n\">{_esc(_pct(t['ltv']))}{mark(legs['ltv'])}</td>"
            f"<td>{_esc(reappraisal_status(e))}</td><td class=\"n\">{_esc(_months(age))}{stale}</td>"
            f"<td class=\"verdict-{_esc(t['verdict'])}\">{_esc(t['verdict'])}</td></tr>"
        )
    return "".join(out)


def render_refi_section(rep: dict) -> str:
    a = rep["assumptions"]
    refi = rep["refi"]
    g = refi["groups"]
    implied_dy = a.min_dscr * a.constant
    binding = (
        f"At these terms the DSCR leg is equivalent to a debt yield of {implied_dy * 100:.2f}% "
        f"(1.25 × the {a.constant * 100:.2f}% constant), "
        + (
            "so it binds slightly harder than the debt-yield leg."
            if implied_dy > a.min_debt_yield
            else "so the 10% debt-yield leg binds first."
        )
    )
    trusts = ", ".join(f"<code>{_short_trust(t)}</code>" for t in rep["dedupe"]["by_trust"])
    stale_ltv = g["all"]["ltv_pass_on_issuance_value_balance"]
    return f"""<section id="refi"><h2>Refinance risk at maturity</h2>
<p class="notes">Office CMBS losses since 2023 have come mostly from loans that cannot refinance when they mature, not from missed
payments along the way. This section asks, loan by loan, whether the property could support a new loan on stated terms when the
current one comes due. Trusts loaded: {trusts}. Pari passu notes of one loan are counted once.</p>
<div class="assume"><b>Assumed refinance terms (not a market quote):</b> {_esc(a.describe())}.
Change them with <code>build --refi-rate</code> and <code>--refi-amort-years</code>. Horizon: refinance date in or before
{a.horizon_end}, including loans already past maturity. {_esc(binding)}</div>
<div class="card"><h3>Who fails which test</h3>{leg_table(g)}
<p class="cap">Share of the balance due to refinance by {a.horizon_end}. "Reported" = share of that balance where the leg could be
computed; a loan with no NOI or no valuation is never counted as a fail on that leg. Interest-only: {_esc(_pct(g['office']['io_share']))}
of office and {_esc(_pct(g['other']['io_share']))} of other balance, which must be repaid in full at maturity.
{_esc(_money(stale_ltv))} of the balance passes the LTV leg only on a valuation that was never updated after securitisation.</p></div>
<div class="grid2" style="margin-top:14px"><div class="card"><h3>By refinance year</h3>{year_table(refi['by_year'])}
<p class="cap">Refinance year = the anticipated repayment date (ARD) when earlier, else final maturity after any extension. It can differ
from the maturity-wall chart above, which uses <code>maturityDate</code> only.</p></div>
<div class="card"><h3>Debt yield (all loans, not only those maturing)</h3>{debt_yield_table(rep['debt_yield'])}
<p class="cap">Debt yield = most recent NOI / balance. Unlike DSCR it does not depend on the coupon, so it shows what a new lender would see.
Lone pari passu notes are excluded.</p></div></div>
<h3 style="margin-top:18px">How current are DSCR and values?</h3>
{staleness_tables(rep['staleness'])}
<div class="grid2" style="margin-top:14px"><div class="card"><h3>Modifications and extensions</h3>{modification_table(rep['modifications'])}
<p class="cap">From <code>modificationCode</code>, <code>postModificationMaturityDate</code> and <code>hyperAmortizingDate</code>.
Extensions (“extend and pretend”) push a loan out of the maturity window without fixing it.</p></div>
<div>{dedupe_tables(rep['dedupe'])}</div></div>
<div class="card" style="margin-top:14px"><h3>Loans due to refinance by {a.horizon_end}</h3><div class="tablewrap"><table class="data">
<thead><tr><th>Property</th><th>Type</th><th>Refinance date</th><th class="n">Balance</th><th class="n">NOI</th><th class="n">Debt yield</th>
<th class="n">DSCR at new terms</th><th class="n">LTV</th><th>Valuation</th><th class="n">DSCR age</th><th>Verdict</th></tr></thead>
<tbody>{exposure_rows(refi['rows'])}</tbody></table></div><p class="cap">✗ = fails that leg.</p></div>
<p class="notes"><b>{_esc(rep["universe_note"])}</b></p>
</section>"""
