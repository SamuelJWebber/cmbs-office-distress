# HANDOFF.md

Rewritten 2026-11-29 on branch `claude/work-orders-2026-11-29` (v0.3 work, WO-STRUCTURED-CREDIT-4). Fast-forwarded into `main` at `b33697f` on Sam's yes (2026-11-29); this note was updated afterwards on the work branch only.

## Status

- v0.2 analytics, parser and dashboard are unchanged. All numbers on `docs/index.html` come from two **synthetic** 16-loan fixtures, not real CMBS data.
- New on this branch: a live fetch path, built and tested offline. **No live run has happened.**
- Tests: all offline, 53 old + 20 new (`tests/test_fetch.py`) pass. `python -m cmbs_distress build --check` is OK.

## What was added

| Piece | Where | Evidence |
|---|---|---|
| Retry/backoff on 429 and 5xx, honouring `Retry-After` (capped 120 s), pacing >= 0.25 s, UA validated first | `ingest.get_with_retry`; `fetch_bytes` wraps it | fixture-proven (faked `urlopen`, no sleeping) |
| `build_index_url`, `pick_ex102` (largest `.xml` without `103`, choice logged), `search_abs_ee` (EDGAR full-text, `forms=ABS-EE`, returns `(cik, name)`) | `ingest.py` | fixture-proven on hand-made JSON in `tests/fixtures/edgar/`; the rule and the response shape are **unverified** against real EDGAR |
| `fetch_trust_filings` (submissions -> last N ABS-EE -> index.json -> EX-102, plus `manifest.json` with URL, size, SHA-256) | `ingest.py` | fixture-proven with an injected getter |
| `discover --query` and `fetch --cik ... --months N --out data/raw/` | `cli.py` (`main(argv, getter=None)`) | fixture-proven; both fail fast without a valid `CMBS_CONTACT` |
| Dispatch-only `live-ingest.yml` (inputs query, ciks, months; contents: read; step 1 fails on empty secret; build is continue-on-error; 14-day artifact; never commits) | `.github/workflows/` | **unverified**: YAML parses, never run |
| README "Configuring live ingestion"; badge and Evidence row no longer say the secret alone enables ingestion; `docs/index.html` rebuilt | README, `render.py` | fixture-proven (`build --check`) |

## The wall

`CMBS_CONTACT` is Sam's secret: value `<name> <contact-email>`, e.g. `gh secret set CMBS_CONTACT -R SamuelJWebber/cmbs-office-distress`. Not set, so the live run has not started.

## After the secret is set (one EDGAR job at a time)

1. `gh workflow run live-ingest.yml -f query="<trust name phrase>"`; read the entities in the log and the saved `discover_response.json`.
2. Pick one conduit trust, then `gh workflow run live-ingest.yml -f ciks="<CIK>" -f months=3`.
3. Download the artifact; compare the real EX-102 element names with `FIELD_LABELS` in `parser.py`. Record what becomes **seen on the data**, including the actual `pick_ex102` choice and whether the search JSON shape matched.
4. If real filings carry a return-to-master-servicer date, `in_special_servicing()` must not count a loan that has gone back.
5. Add trimmed real-shape regression fixtures. Never commit raw filings (`data/raw/` is git-ignored).

## Decided

- PR #1 (Codex) closed on Sam's yes. Its accurate wording is in the README; its digest file never landed.
- Pages is still not enabled (404); it would show synthetic data.

## Waiting on Sam

- The `CMBS_CONTACT` secret (the wall above).

## Rules that still bind

Never hit EDGAR from pytest; UA `<name> <contact-email>` with no URL or parentheses; keep missing numerics `None`; thresholds strict; regenerate `docs/index.html` after parser, analytics or renderer changes.
