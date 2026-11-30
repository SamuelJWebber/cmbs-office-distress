"""Fixture-proven tests for the refinance-risk page section and the `refi` CLI command."""

from __future__ import annotations

import json
import re
from pathlib import Path

from cmbs_distress.cli import main
from cmbs_distress.parser import parse_file
from cmbs_distress.refi import RefiAssumptions
from cmbs_distress.render import render_html

FIX = Path(__file__).parent / "fixtures"
P2 = FIX / "synthetic_cmbs_absee_2026_10.xml"
TRUST_B = FIX / "synthetic_cmbs_absee_trust_b_2026_11.xml"
REPO_ROOT = Path(__file__).resolve().parent.parent


def _doc(**kw):
    res = parse_file(P2)
    return render_html(res, refi_loans=res.loans + parse_file(TRUST_B).loans, **kw)


def test_refi_section_present_with_assumption_labelled():
    doc = _doc()
    assert 'id="refi"' in doc and "Refinance risk at maturity" in doc
    assert "Assumed refinance terms (not a market quote)" in doc
    assert "7.00% rate, 30-year amortising" in doc
    assert "--refi-rate" in doc
    assert "Rule 144A" in doc and "SASB" in doc  # universe note
    # office vs other, by leg and by year
    assert "Fails: Debt yield" in doc and "Fails: LTV on latest valuation" in doc
    assert "By refinance year" in doc and "≤ 2026" in doc


def test_refi_section_dedupe_and_staleness_visible():
    doc = _doc()
    assert "20 notes → <b>19 loans</b>" in doc
    assert "Sixth Avenue Exchange" in doc and "note-only debt yield 11.45%" in doc
    assert "sister notes not loaded" in doc  # TB-06
    assert "Appraisal haircut, split by re-appraisal" in doc and "never pooled" in doc
    assert "How old is the DSCR?" in doc


def test_headline_kpis_carry_staleness_notes():
    doc = _doc()
    assert "Office haircut, re-appraised loans" in doc
    assert "never re-appraised" in doc
    assert re.search(r"office financials median [0-9.]+ months old", doc)


def test_assumptions_change_the_page():
    doc = _doc(refi_assumptions=RefiAssumptions(rate=0.055, amort_years=None))
    assert "5.50% rate, interest-only" in doc
    assert "so the 10% debt-yield leg binds first" in doc


def test_page_stays_self_contained():
    doc = _doc()
    assert "<script src" not in doc and 'href="http' not in doc and "@import" not in doc


def test_cli_refi_text_and_json(capsys):
    assert main(["refi"]) == 0
    out = capsys.readouterr().out
    assert "20 active notes in 2 trust(s) -> 19 loans" in out
    assert "not a market quote" in out
    assert main(["refi", "--json", "--refi-amort-years", "0", "--refi-rate", "0.06"]) == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["assumptions"]["constant"] == 0.06
    assert payload["dedupe"]["exposures"] == 19


def test_cli_other_trust_can_be_disabled(capsys):
    assert main(["refi", "--other-trust"]) == 0
    assert "14 active notes in 1 trust(s) -> 14 loans" in capsys.readouterr().out
