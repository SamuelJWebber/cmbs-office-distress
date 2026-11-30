# cmbs-office-distress

Loan-level SEC Form ABS-EE (CMBS) XML parser, longitudinal multi-filing distress analytics, and self-contained static GitHub Pages dashboard tracking appraisal-reduction haircuts, monthly credit migration, appraisal velocity, the 2026–2028 maturity wall, and distress buckets (DSCR < 1.00x, occupancy < 75%, special servicing, 30+d delinquency) across metros, property types, origination vintages, and maturity cohorts.

> **Status (v0.2):** **Fixture-proven v0.2 longitudinal prototype** — all metrics currently rendered in [`docs/index.html`](docs/index.html) come from two dated synthetic 16-loan SEC ABS-EE CMBS XML fixtures (`tests/fixtures/synthetic_cmbs_absee.xml` dated `2026-10-15` and `tests/fixtures/synthetic_cmbs_absee_2026_10.xml` dated `2026-11-15`). CI validates a configured `CMBS_CONTACT` contact's syntax and rebuilds the fixture dashboard; it does not fetch anything. Live retrieval is the separate dispatch-only `live-ingest` workflow, which needs the secret and has **not yet been run on real filings** (unverified).

## Evidence Discipline

Every claim in this repository uses a strict four-tier evidence vocabulary:

| Tier | Meaning | Current v0.2 scope |
| --- | --- | --- |
| **fixture-proven** | Verified by automated pytest assertions against synthetic XML fixtures | XML parser, snapshot analytics, longitudinal multi-filing migration & velocity engine, static HTML/SVG dashboard, CLI, User-Agent validation |
| **seen on the data** | Observed in a real downloaded SEC Form ABS-EE EX-102 XML filing | None yet |
| **seen live** | Observed on deployed GitHub Pages or a live Actions ingestion run | None yet |
| **unverified** | Written from SEC ABS-EE schema specification, not yet checked against live filings | Live EX-102 tag variations (including `paymentStatusLoanCode` and `originationDate`), alternate label fallbacks, live EDGAR fetch helpers, every v0.4 refinance-risk label and the pari passu matching rule |

## What Is Built

- **Pure Python 3.12 standard library at runtime** (`pyproject.toml`, zero heavy third-party runtime dependencies; `pytest` only for tests).
- **`src/cmbs_distress/parser.py`** — Label-based, namespace-agnostic SEC Form ABS-EE CMBS XML parser extracting:
  - `assetNumber`, `reportingPeriodEndDate`, `originationDate`, `maturityDate`
  - `propertyName`, `propertyTypeCode`, `propertyCity`, `propertyState`
  - `valuationSecuritizationAmount`, `mostRecentValuationAmount`
  - `mostRecentDebtServiceCoverageNetOperatingIncomePercentage`, `mostRecentPhysicalOccupancyPercentage`
  - `specialServicerTransferDate`, `paymentStatusLoanCode`, `currentEndingScheduledBalanceAmount`, `realizedLossToTrustAmount`
  - Rejects `DOCTYPE`/`ENTITY` declarations, preserves missing values as `None`, normalizes 0–100 occupancy scales with explicit parse notes, and tracks multi-property loans.
- **`src/cmbs_distress/analytics.py`** — Single-period pool analytics:
  - Value-weighted appraisal haircut (`1 - sum(recent) / sum(securitization)` over loans reporting both valuations)
  - 2026–2028 maturity-wall balance, share, and office vs. other breakdown by calendar year
  - Distress buckets (`DSCR < 1.00x`, `Occupancy < 75%`, `Special servicing`, and `Any distress flag`) with strict boundary semantics and reporting coverage counts
  - Metro × Property-Type rollups reconciling 100% of loan count, balance, and realized loss
- **`src/cmbs_distress/longitudinal.py`** — Multi-filing longitudinal surveillance engine matching loans by `asset_number` across 2+ dated loan tapes:
  - **Special-servicing inflows & outflows**: newly transferred loans ($ and count, office breakdown), returns to master servicing, and resolutions out of special servicing
  - **Appraisal-haircut velocity**: matched-pair month-over-month valuation change ($ and %) and value-weighted haircut widening across pool, office, metro, property type, and individual movers (tracking newly appraised loans separately without distorting matched velocity)
  - **DSCR & occupancy migration matrix**: strict-threshold transitions across `Healthy` (DSCR >= 1.25x & Occ >= 85%) -> `Watch` (1.00x–1.25x or 75%–85%) -> `Distressed` (DSCR < 1.00x or Occ < 75%) plus `Resolved / Liq`, computed for combined credit tier and standalone DSCR/occupancy alongside explicit `< 1.00x` / `< 75%` threshold crossings
  - **Delinquency transitions**: newly 30+d delinquent loans, cures, severity rolls, and resolutions derived strictly from reported `paymentStatusLoanCode` values
  - **Incremental realized losses & liquidations**: month-over-month realized-loss deltas (never double-counting previously liquidated loans), liquidation loss severity, full payoffs without loss, and active modification losses
  - **Vintage & maturity-year cohort exposure tables**: reconciling pool share, office share, distress, special-servicing inflows, haircuts, MoM valuation velocity, and incremental losses across maturity years and origination vintages
- **`src/cmbs_distress/render.py`** — Generates a deterministic, self-contained static dashboard at `docs/index.html` (embedded CSS, 5 inline SVG charts including MoM appraisal valuation waterfall and multi-period distress trajectory, credit migration matrix, transition log, maturity/vintage cohort tables, Metro × Property-Type heatmap, and client-side filterable/sortable loan table with zero external scripts or fonts).
- **`src/cmbs_distress/ingest.py`** — Actions-ready SEC EDGAR fetcher enforcing a compliant `"<name> <contact-email>"` User-Agent from `CMBS_CONTACT` (no URLs or parentheses) and polite request pacing. Never invoked by tests.

## Refinance risk at maturity (v0.4 branch work, fixture-proven only)

Office CMBS losses since 2023 have come mostly from **maturity default**: the loan cannot be refinanced when it comes due. DSCR < 1.00x and occupancy < 75% are term-default flags and miss that. `src/cmbs_distress/refi.py` adds the maturity view; the dashboard shows it as a **Refinance risk at maturity** section.

| Piece | Definition | Evidence |
| --- | --- | --- |
| New parser fields | `mostRecentNetOperatingIncomeAmount` and `netOperatingIncomeSecuritizationAmount` (summed over property blocks), `reportPeriodInterestRatePercentage`, `interestOnlyIndicator`, `mostRecentFinancialsEndDate`, `mostRecentValuationDate`, `valuationSecuritizationDate`, `modificationCode`, `lastModificationDate`, `postModificationMaturityDate`, `hyperAmortizingDate` (ARD), `loanStructureCode` (pari passu = `PP`) | fixture-proven parsing; **labels unverified** against real EX-102 |
| Debt yield | most recent NOI / balance; pools value-weighted (Σ NOI / Σ balance); buckets < 8%, 8–10%, ≥ 10%. Missing NOI gives None, never 0 | fixture-proven |
| Refinance test | at an **assumed** rate (default 7.00%, 30-year amortising; `--refi-rate`, `--refi-amort-years`, 0 = IO): DSCR ≥ 1.25x **and** debt yield ≥ 10% **and** LTV on the latest valuation ≤ 65%. Fails are strict (< 1.25x, < 10%, > 65%). Refinance date = ARD if earlier, else maturity after extension; window = on or before 2028, including loans already past maturity. Reported by leg, office vs other, by year | fixture-proven |
| Staleness | DSCR age = reporting date − financials end date (≤ 12, 12–18, > 18 months). Haircuts split into re-appraised / not re-appraised / unknown and **never pooled** (servicers re-appraise mostly troubled loans, so a pooled haircut is biased toward zero) | fixture-proven |
| Modifications | counts and balance by `modificationCode`, extensions, matured-but-outstanding, ARD loans | fixture-proven |
| Pari passu dedupe | notes of one loan in different loaded trusts (matched on property name, city, state, maturity) become one exposure: dollars add, loan counts and debt yield do not double-count. A lone pari passu note is "incomplete" and not scored | fixture-proven with a loan split across two synthetic trusts; matching rule **unverified** on real data |
| Universe | ABS-EE covers public (mostly conduit) trusts; most SASB office deals are 144A and file none | stated on the page |

```bash
python -m cmbs_distress refi                                   # text summary (both synthetic trusts)
python -m cmbs_distress refi --refi-rate 0.06 --refi-amort-years 0 --json
python -m cmbs_distress build --other-trust                    # page without the second trust
```

The numbers in that section come from synthetic fixtures (trust A plus `tests/fixtures/synthetic_cmbs_absee_trust_b_2026_11.xml`) and describe no real trust.

## Quickstart

```bash
python -m pip install -e ".[test]"
python -m pytest -v

# Inspect two-period synthetic fixture summary (defaults to both v0.2 fixtures)
python -m cmbs_distress inspect

# Compare dated loan tapes directly (add --json for machine-readable output)
python -m cmbs_distress compare

# Regenerate docs/index.html cleanly
python -m cmbs_distress build

# Verify docs/index.html is in sync with the fixtures
python -m cmbs_distress build --check
```

## Configuring live ingestion

Live fetching runs on a GitHub Actions runner through the manual `live-ingest` workflow. It is **fixture-proven offline** (fake HTTP getter, retry/backoff, EX-102 selection) and **unverified on real filings**: the EX-102 choice (largest `.xml` without `103` in its name) and the full-text search response shape are borrowed or from memory until a first live run.

SEC EDGAR fair-access rules require every automated request to declare a contact in the `User-Agent` header in `"<name> <contact-email>"` format (never a URL or parentheses). The code paces requests at no less than 0.25 s and retries 429/5xx responses, honouring `Retry-After`.

1. Add a GitHub Actions secret named `CMBS_CONTACT`, e.g.:
   ```text
   cmbs-office-distress maintainer@example.com
   ```
   (`gh secret set CMBS_CONTACT -R <owner>/cmbs-office-distress`, then paste the value.)
2. Validate the format without any network call:
   ```bash
   CMBS_CONTACT="cmbs-office-distress maintainer@example.com" python -m cmbs_distress check-contact
   ```
3. Find issuing entities, then fetch recent filings (one EDGAR job at a time):
   ```bash
   gh workflow run live-ingest.yml -f query="<trust name phrase>"
   gh workflow run live-ingest.yml -f ciks="<CIK1>,<CIK2>" -f months=3
   ```
   The run uploads `data/raw/` (EX-102 XML plus `manifest.json` with URL, size and SHA-256) and a throwaway `out/index.html` as a 14-day artifact. It never commits, and `data/raw/` is git-ignored.
4. The same commands work locally with `CMBS_CONTACT` exported (`python -m cmbs_distress discover --query "..."`, `python -m cmbs_distress fetch --cik <CIK> --months 3 --out data/raw/`). Tests never call them live.

## Repository Layout

```text
├── pyproject.toml
├── src/cmbs_distress/
│   ├── __init__.py
│   ├── __main__.py
│   ├── parser.py
│   ├── analytics.py
│   ├── longitudinal.py
│   ├── render.py
│   ├── refi.py
│   ├── render_refi.py
│   ├── ingest.py
│   └── cli.py
├── tests/
│   ├── fixtures/
│   │   ├── synthetic_cmbs_absee.xml
│   │   ├── synthetic_cmbs_absee_2026_10.xml
│   │   └── synthetic_cmbs_absee_trust_b_2026_11.xml
│   ├── test_parser.py
│   ├── test_parser_refi.py
│   ├── test_refi.py
│   ├── test_render_refi.py
│   ├── test_analytics.py
│   ├── test_longitudinal.py
│   ├── test_render.py
│   ├── test_ingest.py
│   ├── test_fetch.py
│   ├── test_cli.py
│   └── test_no_leaks.py
├── docs/index.html
├── .github/workflows/ci.yml
├── .github/workflows/live-ingest.yml
├── CLAUDE.md
└── HANDOFF.md
```

## Disclaimer

This repository is an engineering prototype for public-filing analytics and is not investment advice. The v0.2 synthetic fixtures do not represent any real commercial mortgage loan, borrower, property, or securitization trust.
