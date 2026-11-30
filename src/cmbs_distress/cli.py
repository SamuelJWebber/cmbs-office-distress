"""Command-line interface for cmbs-office-distress."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Sequence

from .ingest import Getter

from .analytics import summarize
from .ingest import fetch_bytes, fetch_trust_filings, resolve_user_agent, search_abs_ee
from .longitudinal import compare_tapes, load_dated_tapes
from .parser import ParseResult, parse_files
from .refi import RefiAssumptions, refi_report
from .render import (
    BADGE,
    fmt_money,
    fmt_pct,
    fmt_pp,
    fmt_signed_money,
    fmt_signed_pct,
    fmt_x,
    render_html,
    write_dashboard,
)

DEFAULT_FIXTURE = Path("tests/fixtures/synthetic_cmbs_absee.xml")
DEFAULT_SECOND_FIXTURE = Path("tests/fixtures/synthetic_cmbs_absee_2026_10.xml")
DEFAULT_FIXTURES = (DEFAULT_FIXTURE, DEFAULT_SECOND_FIXTURE)
DEFAULT_TRUST_B = Path("tests/fixtures/synthetic_cmbs_absee_trust_b_2026_11.xml")
DEFAULT_OTHER_TRUSTS = (DEFAULT_TRUST_B,)
DEFAULT_OUTPUT = Path("docs/index.html")


def _load_inputs(paths: Sequence[str | Path]) -> tuple[ParseResult, dict | None]:
    """Load input XML file(s); enable longitudinal comparison when 2+ dated periods exist."""
    tapes = load_dated_tapes(paths)
    if len(tapes) >= 2 and all(t.as_of is not None for t in tapes):
        longitudinal = compare_tapes(tapes)
        return tapes[-1], longitudinal
    return parse_files(paths), None


def _add_refi_args(sp: argparse.ArgumentParser) -> None:
    sp.add_argument(
        "--other-trust",
        nargs="*",
        default=[str(fp) for fp in DEFAULT_OTHER_TRUSTS],
        help="ABS-EE XML of OTHER trusts for the same period, used only by the refinance-risk section "
        "(pari passu notes are collapsed across trusts). Defaults to the synthetic trust-B fixture; pass "
        "--other-trust with no files for none.",
    )
    sp.add_argument(
        "--refi-rate",
        type=float,
        default=RefiAssumptions().rate,
        help="Assumed refinance rate as a decimal (default 0.07). An assumption, not a market quote.",
    )
    sp.add_argument(
        "--refi-amort-years",
        type=int,
        default=RefiAssumptions().amort_years,
        help="Amortisation of the assumed new loan in years; 0 = interest-only (default 30).",
    )


def _refi_inputs(result: ParseResult, args: argparse.Namespace) -> tuple[list, RefiAssumptions, list[str]]:
    warnings: list[str] = []
    loans = list(result.loans)
    if args.other_trust:
        other = parse_files(args.other_trust)
        if other.as_of and result.as_of and other.as_of != result.as_of:
            warnings.append(f"other-trust tapes are as of {other.as_of}, the main tape {result.as_of}")
        loans += other.loans
    a = RefiAssumptions(rate=args.refi_rate, amort_years=args.refi_amort_years or None)
    return loans, a, warnings


def _build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="cmbs-distress",
        description="Parse SEC Form ABS-EE CMBS XML and build the static distress dashboard.",
    )
    sub = p.add_subparsers(dest="cmd", required=True)
    default_inputs = [str(fp) for fp in DEFAULT_FIXTURES]

    b = sub.add_parser("build", help="Parse XML tape(s) and generate docs/index.html.")
    b.add_argument(
        "-i",
        "--input",
        nargs="+",
        default=default_inputs,
        help="Input ABS-EE XML file(s). Defaults to the v0.2 two-period synthetic fixtures.",
    )
    b.add_argument(
        "-o",
        "--output",
        default=str(DEFAULT_OUTPUT),
        help="Output HTML path (default: docs/index.html).",
    )
    b.add_argument("--title", default="CMBS Office Distress Monitor", help="HTML page title.")
    b.add_argument("--badge", default=BADGE, help="Evidence banner text.")
    b.add_argument("--summary-json", default=None, help="Optional path to write summary JSON.")
    b.add_argument(
        "--check",
        action="store_true",
        help="Do not write output; exit 1 if the existing output file is missing or stale.",
    )
    _add_refi_args(b)

    rf = sub.add_parser("refi", help="Print the refinance-risk summary (debt yield, refi test, staleness, dedupe).")
    rf.add_argument("-i", "--input", nargs="+", default=default_inputs, help="Main trust XML tape(s).")
    rf.add_argument("--json", action="store_true", dest="as_json", help="Emit JSON (exposure rows omitted).")
    _add_refi_args(rf)

    ins = sub.add_parser("inspect", help="Print pool summary metrics from XML tape(s).")
    ins.add_argument(
        "-i",
        "--input",
        nargs="+",
        default=default_inputs,
        help="Input ABS-EE XML file(s).",
    )
    ins.add_argument("--json", action="store_true", dest="as_json", help="Emit JSON summary.")

    cmp_p = sub.add_parser(
        "compare",
        help="Compare two or more dated XML loan tapes and report longitudinal migrations.",
    )
    cmp_p.add_argument(
        "-i",
        "--input",
        nargs="+",
        default=default_inputs,
        help="Two or more dated ABS-EE XML files.",
    )
    cmp_p.add_argument("--json", action="store_true", dest="as_json", help="Emit JSON report.")

    chk = sub.add_parser(
        "check-contact",
        help="Validate CMBS_CONTACT User-Agent format without making any network call.",
    )
    chk.add_argument("--contact", default=None, help="Override CMBS_CONTACT for validation.")

    disc = sub.add_parser(
        "discover",
        help="Search EDGAR full text for ABS-EE filers (live; needs CMBS_CONTACT). Run on a runner.",
    )
    disc.add_argument("--query", required=True, help='Search phrase, e.g. "Benchmark Mortgage Trust".')
    disc.add_argument("--out", default="data/raw/", help="Directory for the saved raw response.")

    fe = sub.add_parser(
        "fetch",
        help="Fetch recent ABS-EE EX-102 XML for trust CIK(s) (live; needs CMBS_CONTACT). Run on a runner.",
    )
    fe.add_argument("--cik", action="append", required=True, help="Issuing-entity CIK; repeat for several.")
    fe.add_argument("--months", type=int, default=3, help="Most recent ABS-EE filings per CIK (default 3).")
    fe.add_argument("--out", default="data/raw/", help="Output directory (default data/raw/, git-ignored).")

    return p


def cmd_build(args: argparse.Namespace) -> int:
    result, longitudinal = _load_inputs(args.input)
    refi_loans, assumptions, warnings = _refi_inputs(result, args)
    for w in warnings:
        print(f"WARNING: {w}", file=sys.stderr)
    out = Path(args.output)
    rendered = render_html(
        result,
        title=args.title,
        badge=args.badge,
        longitudinal=longitudinal,
        refi_loans=refi_loans,
        refi_assumptions=assumptions,
    )
    period_note = (
        f" across {longitudinal['period_count']} periods ({longitudinal['start_as_of']} -> {longitudinal['end_as_of']})"
        if longitudinal
        else ""
    )

    if args.check:
        if not out.exists():
            print(f"STALE: {out} does not exist.", file=sys.stderr)
            return 1
        existing = out.read_text(encoding="utf-8")
        if existing != rendered:
            print(f"STALE: {out} differs from freshly rendered output.", file=sys.stderr)
            return 1
        print(f"OK: {out} is up to date ({len(result.loans)} loans{period_note}).")
        return 0

    write_dashboard(
        result,
        out,
        title=args.title,
        badge=args.badge,
        longitudinal=longitudinal,
        refi_loans=refi_loans,
        refi_assumptions=assumptions,
    )

    if args.summary_json:
        sp = Path(args.summary_json)
        sp.parent.mkdir(parents=True, exist_ok=True)
        payload = summarize(result.loans)
        if longitudinal is not None:
            payload["longitudinal"] = longitudinal
        sp.write_text(json.dumps(payload, indent=2, sort_keys=True) + "\n", encoding="utf-8")

    print(f"Wrote {out} ({len(result.loans)} loans from {result.source}{period_note}).")
    return 0


def cmd_refi(args: argparse.Namespace) -> int:
    result, _ = _load_inputs(args.input)
    loans, a, warnings = _refi_inputs(result, args)
    for w in warnings:
        print(f"WARNING: {w}", file=sys.stderr)
    rep = refi_report(loans, a)
    g = rep["refi"]["groups"]
    if args.as_json:
        payload = {
            "assumptions": {"rate": a.rate, "amort_years": a.amort_years, "constant": a.constant,
                            "min_dscr": a.min_dscr, "min_debt_yield": a.min_debt_yield, "max_ltv": a.max_ltv,
                            "horizon_end": a.horizon_end},
            "groups": g,
            "by_year": rep["refi"]["by_year"],
            "debt_yield": rep["debt_yield"],
            "staleness": rep["staleness"],
            "modifications": rep["modifications"],
            "dedupe": rep["dedupe"],
            "universe_note": rep["universe_note"],
        }
        print(json.dumps(payload, indent=2, sort_keys=True, default=str))
        return 0
    d = rep["dedupe"]
    print(f"Assumed terms: {a.describe()} (an assumption, not a market quote)")
    print(f"Loaded:        {d['notes']} active notes in {len(d['by_trust'])} trust(s) -> {d['exposures']} loans")
    for side in ("office", "other"):
        s = g[side]
        legs = ", ".join(f"{k} {fmt_pct(v['fail_share'])}" for k, v in s["legs"].items())
        print(
            f"{side.capitalize():<7} due by {a.horizon_end}: {fmt_money(s['balance'])} in {s['count']} loans; "
            f"fails a leg {fmt_pct(s['fail_any_share'])} ({legs}); passes {fmt_pct(s['pass_share'])}"
        )
    dy = rep["debt_yield"]
    print(f"Debt yield:    office {fmt_pct(dy['office']['debt_yield'])}, other {fmt_pct(dy['other']['debt_yield'])}")
    v = rep["staleness"]["valuation"]
    print(
        f"Haircut:       re-appraised {fmt_pct(v['re-appraised']['haircut'])} ({v['re-appraised']['count']} loans); "
        f"not re-appraised {fmt_pct(v['not re-appraised']['haircut'])} ({v['not re-appraised']['count']}); never pooled"
    )
    print(f"Note:          {rep['universe_note']}")
    return 0


def cmd_inspect(args: argparse.Namespace) -> int:
    result, longitudinal = _load_inputs(args.input)
    summary = summarize(result.loans)
    if args.as_json:
        payload = dict(summary)
        if longitudinal is not None:
            payload["longitudinal"] = longitudinal
        print(json.dumps(payload, indent=2, sort_keys=True))
        return 0
    ov = summary["overall"]
    of = summary["office"]
    wall = summary["maturity_wall"]
    d = summary["distress"]
    print(f"Source:        {result.source}")
    print(f"As of:         {result.as_of.isoformat() if result.as_of else 'unknown'}")
    print(f"Pool:          {ov['loans']} loans, {fmt_money(ov['balance'])} balance")
    print(f"Office:        {of['loans']} loans, {fmt_money(of['balance'])} balance, wtd DSCR {fmt_x(of['wtd_dscr'])}")
    print(f"Maturity wall: {fmt_money(wall['balance'])} ({fmt_pct(wall['share'])}) across {wall['count']} loans (2026-2028)")
    print(f"Haircut:       pool {fmt_pct(summary['pool_haircut']['haircut'])}, office {fmt_pct(summary['office_haircut']['haircut'])}")
    print(f"Distressed:    {fmt_pct(d['any']['share'])} any flag | {fmt_pct(d['special_servicing']['share'])} special servicing")
    print(f"Realized loss: {fmt_money(ov['realized_loss'])}")
    if longitudinal is not None:
        lt = longitudinal["latest_transition"]
        ss = lt["special_servicing"]
        vel = lt["appraisal_velocity"]
        mig = lt["migration"]["combined"]
        losses = lt["losses_and_liquidations"]
        delinq = lt["delinquency"]
        print(f"Longitudinal:  {lt['prev_as_of']} -> {lt['curr_as_of']} ({lt['matched_count']} matched loans)")
        print(f"  SS inflows:  {ss['inflow_count']} loans, {fmt_money(ss['inflow_balance'])}")
        print(
            f"  Appraisals:  {fmt_signed_money(vel['valuation_change'])} ({fmt_signed_pct(vel['valuation_change_pct'])}) "
            f"| office {fmt_signed_money(vel['office']['valuation_change'])} ({fmt_pp(vel['office']['haircut_change'])} haircut)"
        )
        print(
            f"  Migration:   {mig['downgraded']['count']} downgraded ({fmt_money(mig['downgraded']['prior_balance'])}), "
            f"{mig['upgraded']['count']} upgraded, {mig['resolved']['count']} resolved"
        )
        print(
            f"  Inc. loss:   {fmt_money(losses['incremental_loss'])} across {losses['liquidation_count']} liquidation(s) "
            f"| new delinq {delinq['newly_delinquent']['count']} ({fmt_money(delinq['newly_delinquent']['balance'])})"
        )
    if result.notes:
        print("Notes:")
        for note in result.notes:
            print(f"  - {note}")
    return 0


def cmd_compare(args: argparse.Namespace) -> int:
    tapes = load_dated_tapes(args.input)
    try:
        report = compare_tapes(tapes)
    except ValueError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1
    if args.as_json:
        print(json.dumps(report, indent=2, sort_keys=True))
        return 0
    lt = report["latest_transition"]
    ss = lt["special_servicing"]
    vel = lt["appraisal_velocity"]
    mig = lt["migration"]["combined"]
    delinq = lt["delinquency"]
    losses = lt["losses_and_liquidations"]
    print(f"Periods:            {report['start_as_of']} -> {report['end_as_of']} ({report['period_count']} filings)")
    print(f"Balance change:     {fmt_money(lt['prev_balance'])} -> {fmt_money(lt['curr_balance'])} ({fmt_signed_money(lt['balance_change'])})")
    print(f"SS inflows:         {ss['inflow_count']} loans, {fmt_money(ss['inflow_balance'])} (office {fmt_money(ss['inflow_office_balance'])})")
    print(
        f"Appraisal velocity: {fmt_signed_money(vel['valuation_change'])} ({fmt_signed_pct(vel['valuation_change_pct'])}) "
        f"| office {fmt_signed_money(vel['office']['valuation_change'])} ({fmt_signed_pct(vel['office']['valuation_change_pct'])})"
    )
    print(
        f"Credit migration:   {mig['downgraded']['count']} downgraded ({fmt_money(mig['downgraded']['prior_balance'])}), "
        f"{mig['upgraded']['count']} upgraded, {mig['resolved']['count']} resolved"
    )
    print(
        f"Delinquency:        {delinq['newly_delinquent']['count']} new ({fmt_money(delinq['newly_delinquent']['balance'])}), "
        f"{delinq['worsened']['count']} rolled deeper, active {fmt_pct(delinq['curr_active_delinquent_share'])}"
    )
    print(
        f"Realized losses:    +{fmt_money(losses['incremental_loss'])} ({losses['liquidation_count']} liquidation, "
        f"{fmt_pct(losses['weighted_loss_severity'])} severity)"
    )
    return 0


def cmd_check_contact(args: argparse.Namespace) -> int:
    try:
        ua = resolve_user_agent(args.contact)
    except ValueError as exc:
        print(f"INVALID: {exc}", file=sys.stderr)
        return 1
    print(f"VALID: SEC User-Agent format accepted ({len(ua)} chars).")
    return 0


def _live_getter() -> "Getter":
    ua = resolve_user_agent()  # validates CMBS_CONTACT; raises ValueError if unset/malformed
    return lambda url: fetch_bytes(url, user_agent=ua)


def cmd_discover(args: argparse.Namespace, getter=None) -> int:
    try:
        getter = getter or _live_getter()
        entities, raw = search_abs_ee(args.query, getter)
    except (ValueError, OSError) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    (out / "discover_response.json").write_bytes(raw)
    for cik, name in entities:
        print(f"{cik}\t{name}")
    print(f"{len(entities)} ABS-EE filer(s); raw response saved to {out / 'discover_response.json'}")
    return 0


def cmd_fetch(args: argparse.Namespace, getter=None) -> int:
    if args.months < 1:
        print("ERROR: --months must be >= 1", file=sys.stderr)
        return 1
    try:
        getter = getter or _live_getter()
        entries = fetch_trust_filings(args.cik, args.months, args.out, getter)
    except (ValueError, OSError) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1
    got = sum(1 for e in entries if e["file"])
    print(f"Fetched {got} EX-102 file(s) from {len(entries)} filing(s); manifest at {Path(args.out) / 'manifest.json'}")
    return 0 if got else 1


def main(argv: Sequence[str] | None = None, getter=None) -> int:
    args = _build_parser().parse_args(argv)
    if args.cmd == "build":
        return cmd_build(args)
    if args.cmd == "refi":
        return cmd_refi(args)
    if args.cmd == "inspect":
        return cmd_inspect(args)
    if args.cmd == "compare":
        return cmd_compare(args)
    if args.cmd == "check-contact":
        return cmd_check_contact(args)
    if args.cmd == "discover":
        return cmd_discover(args, getter)
    if args.cmd == "fetch":
        return cmd_fetch(args, getter)
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
