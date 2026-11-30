# HANDOFF.md

Rewritten 2026-11-30 on branch `claude/r2-refi-risk` (WO-R2-STRUCTURED-CREDIT-4), branched from `main` at `b33697f`. **Not merged to `main`.**

## Status

- Everything on `docs/index.html` is still **synthetic**. No live EDGAR run has happened: the `CMBS_CONTACT` secret is not set.
- New on this branch: a refinance-risk model (maturity default, not only term default) and pari passu de-duplication across trusts.
- Tests: all offline. 73 old + 33 new = **106 pass**. `python -m cmbs_distress build --check` is OK.
- One old test was edited: `test_render.py::test_write_dashboard_and_committed_docs_match_v02_fixtures` now passes the trust-B loans, because the default build (and so the committed page) includes the second synthetic trust.

## What was added

| Piece | Where | Evidence |
|---|---|---|
| Parser fields: NOI recent / at securitisation (summed over property blocks; None if any block is missing it), note rate (percent scale rescaled, with a note), IO indicator, financials end date, valuation date and securitisation valuation date, modification code and date, post-modification maturity, ARD (`hyperAmortizingDate`), `loanStructureCode`. `Loan.trust` = source file stem | `parser.py` | fixture-proven; **every new label unverified** (written from the ABS-EE CMBS spec as remembered) |
| Exposures: pari passu notes in different loaded trusts collapse into one loan (fingerprint: property name, city, state, maturity). Never merged inside one trust. A lone `PP` note is "incomplete" and not scored | `refi.build_exposures` | fixture-proven (loan split across trusts A and B) |
| Debt yield, value-weighted, buckets < 8 / 8-10 / >= 10% | `refi.debt_yield_summary` | fixture-proven |
| Refinance test: DSCR at assumed terms >= 1.25x, debt yield >= 10%, LTV on latest valuation <= 65%; strict fails; per leg, fail-any, fail-all, pass, unknown, incomplete; office vs other; by refinance year | `refi.refi_test`, `refi_summary`, `RefiAssumptions` | fixture-proven, boundary cases hand-computed |
| Staleness: DSCR age buckets; haircut split re-appraised / not / unknown, never pooled | `refi.staleness_summary` | fixture-proven |
| Modifications, extensions, matured-outstanding, ARD | `refi.modification_summary` | fixture-proven |
| Page section "Refinance risk at maturity" (tables with inline bars, no new SVG), assumption box, universe note (public conduits; SASB 144A files no ABS-EE); staleness notes on the DSCR KPI; haircut KPI now shows re-appraised loans only | `render_refi.py`, `render.py` | fixture-proven |
| CLI: `refi [--json]`; `build`/`refi` take `--other-trust`, `--refi-rate`, `--refi-amort-years` | `cli.py` | fixture-proven |

Default assumption: **7.00%, 30-year amortising** (constant 7.98%). It is an assumption, labelled on the page, never a market quote. At these terms DSCR >= 1.25x is the same as debt yield >= 9.98%, so the DSCR and debt-yield legs nearly coincide; at lower rates or IO the debt-yield leg binds alone.

## Synthetic headline (fixture data, describes no real trust)

Trusts A (Nov 2026 tape) + B: 20 notes -> 19 loans. Due to refinance by 2028: office $510.0M in 10 loans, 79.0% fails at least one leg, 10.2% passes all three; other types $101.0M, 57.4% fails. The split loan (Sixth Avenue Exchange) has a 11.45% debt yield on trust A's note alone and 9.00% on the whole loan: the per-trust view would pass it on that leg.

## Weak spots found and not fixed (worth knowing before the live run)

1. **Balloon = current balance.** For amortising loans the refinance amount ignores amortisation still to come (slightly conservative). Parsing `originalAmortizationTermNumber` would fix it.
2. **Pari passu linking is a heuristic.** ABS-EE has no cross-trust loan id (unverified). Property names may differ in spelling between trusts; a live check on two trusts sharing a known loan is needed. `PP` as the code value is a guess.
3. **Debt yield on a pari passu exposure** uses only the loaded notes; it overstates if a sister note is in a trust not loaded.
4. **Multi-trust longitudinal comparison** (`load_dated_tapes`) merges same-date trusts and matches on `assetNumber`; two trusts with the same asset number would raise "duplicate asset_number". That is why trust B enters only through `--other-trust`. Keying on (CIK, assetNumber) from the fetch manifest is the fix.
5. **Primary balance and special-servicing labels** (`currentEndingScheduledBalanceAmount`, `specialServicerTransferDate`) may not be the real EX-102 names; the remembered ones (`reportPeriodEndScheduledLoanBalanceAmount`, `mostRecentSpecialServicerTransferDate`) are already alternates. Check on the first real file.
6. **Valuations** still come from the first property block for multi-property loans (NOI is summed); LTV for those loans uses the first property's value.
7. The page already overflowed at phone width on `main` (552 px at a 390 px viewport, older sections); the new section does not add to it.

## After CMBS_CONTACT is set (one EDGAR job at a time)

1. `gh workflow run live-ingest.yml -f query="<trust name phrase>"`; pick one conduit with meaningful office exposure.
2. `gh workflow run live-ingest.yml -f ciks="<CIK>" -f months=3`; download the artifact.
3. Compare real element names with `FIELD_LABELS` and `SUMMED_PROPERTY_LABELS`; record each new label as **seen on the data** or failing; fix mismatches with a trimmed real-shape fixture (never commit `data/raw/`).
4. Report that trust's office refinance fail share as "seen on the data, one trust, assumed rate X".
5. If real filings carry a return-to-master-servicer date, `in_special_servicing()` must not count a loan that has gone back.

## Waiting on Sam

- Merge `claude/r2-refi-risk` to `main` (recommended), or leave it.
- `CMBS_CONTACT` secret, for the live validation above.
- PR #1 (Codex): close (recommended) or merge, as before.
- Pages stays off while the page is synthetic.

## Rules that still bind

Never hit EDGAR from pytest; UA `<name> <contact-email>`, no URL or parentheses; pacing >= 0.25 s; missing numerics stay `None`; thresholds strict; haircuts value-weighted; regenerate `docs/index.html` and run `build --check` after parser, analytics or renderer changes; label every claim with an evidence tier.
