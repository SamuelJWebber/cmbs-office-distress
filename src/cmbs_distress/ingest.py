"""Actions-ready SEC EDGAR Form ABS-EE ingestion module.

IMPORTANT:
- This module is NEVER invoked by pytest (enforced by tests/test_ingest.py and
  tests/test_no_leaks.py).
- SEC EDGAR requires a compliant User-Agent of the form
  ``"<Name or App> <contact-email>"`` (for example ``"cmbs-office-distress maintainer@example.com"``).
  Never put a URL in parentheses in the User-Agent string.
- Configure ``CMBS_CONTACT`` as an environment variable or GitHub Actions secret
  containing that compliant User-Agent value before calling any live fetch helper.

Evidence status:
- User-Agent validation, URL construction, retry/backoff, EX-102 selection, discovery parsing and the
  fetch pipeline (with an injected fake getter) are **fixture-proven** via unit tests.
- Live SEC EDGAR HTTP calls and real EX-102 schema discovery are **unverified** until run
  in GitHub Actions with ``CMBS_CONTACT`` configured.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any, Callable

log = logging.getLogger(__name__)

# A getter takes a URL and returns the raw response bytes. The CLI passes
# ``fetch_bytes`` in; tests pass a fake so nothing ever touches the network.
Getter = Callable[[str], bytes]

SEC_SUBMISSIONS_URL = "https://data.sec.gov/submissions/CIK{cik10}.json"
SEC_ARCHIVE_BASE = "https://www.sec.gov/Archives/edgar/data"
SEC_FULLTEXT_URL = "https://efts.sec.gov/LATEST/search-index"

# Retry policy for transient SEC responses (429 and 5xx).
RETRY_STATUSES = frozenset({429, 500, 502, 503, 504})
DEFAULT_MAX_RETRIES = 4
DEFAULT_BACKOFF_SECONDS = 2.0
MAX_RETRY_AFTER_SECONDS = 120.0

# Require a contact email in the User-Agent and forbid URLs / parenthesised URLs.
_EMAIL_RE = re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b")
_FORBIDDEN_UA_RE = re.compile(r"https?://|\([^)]*\)", re.IGNORECASE)

# Polite SEC fair-access ceiling is 10 requests/second; stay well underneath.
DEFAULT_MIN_INTERVAL_SECONDS = 0.25


def validate_user_agent(user_agent: str | None) -> str:
    """Validate and normalize an SEC-compliant ``"<name> <contact-email>"`` User-Agent.

    Raises ``ValueError`` if missing, lacks a name + email pair, or contains a URL
    or parenthesised clause.
    """
    if not user_agent or not user_agent.strip():
        raise ValueError(
            "CMBS_CONTACT is not set. Set CMBS_CONTACT to '<name> <contact-email>' "
            "before fetching from SEC EDGAR."
        )
    ua = " ".join(user_agent.strip().split())
    if _FORBIDDEN_UA_RE.search(ua):
        raise ValueError(
            "CMBS_CONTACT must be '<name> <contact-email>' without URLs or parentheses."
        )
    match = _EMAIL_RE.search(ua)
    if not match:
        raise ValueError(
            "CMBS_CONTACT must include a contact email in '<name> <contact-email>' format."
        )
    # Require a non-empty name token outside the email address itself.
    remaining = (ua[: match.start()] + " " + ua[match.end() :]).strip()
    if not remaining:
        raise ValueError(
            "CMBS_CONTACT must include a name/application identifier before the contact email."
        )
    return ua


def resolve_user_agent(explicit: str | None = None, env_var: str = "CMBS_CONTACT") -> str:
    """Resolve and validate the SEC User-Agent from an explicit value or ``CMBS_CONTACT``."""
    raw = explicit if explicit is not None else os.environ.get(env_var)
    return validate_user_agent(raw)


def normalize_cik(cik: str | int) -> str:
    """Return a zero-padded 10-digit CIK string."""
    digits = re.sub(r"\D", "", str(cik))
    if not digits:
        raise ValueError(f"Invalid CIK: {cik!r}")
    return digits.zfill(10)


def build_submissions_url(cik: str | int) -> str:
    return SEC_SUBMISSIONS_URL.format(cik10=normalize_cik(cik))


def build_exhibit_url(cik: str | int, accession_number: str, filename: str) -> str:
    """Build the SEC EDGAR Archives URL for an ABS-EE exhibit XML file."""
    cik_int = str(int(normalize_cik(cik)))
    acc_clean = accession_number.replace("-", "").strip()
    if not acc_clean.isdigit():
        raise ValueError(f"Invalid accession number: {accession_number!r}")
    fname = filename.strip().lstrip("/")
    if not fname or ".." in fname:
        raise ValueError(f"Invalid exhibit filename: {filename!r}")
    return f"{SEC_ARCHIVE_BASE}/{cik_int}/{acc_clean}/{fname}"


def extract_abs_ee_filings(submissions: dict[str, Any], limit: int = 5) -> list[dict[str, str]]:
    """Extract recent Form ABS-EE metadata entries from a SEC submissions JSON payload."""
    recent = submissions.get("filings", {}).get("recent", {})
    forms = recent.get("form", [])
    accessions = recent.get("accessionNumber", [])
    dates = recent.get("filingDate", [])
    primary_docs = recent.get("primaryDocument", [])

    out: list[dict[str, str]] = []
    for form, acc, fdate, doc in zip(forms, accessions, dates, primary_docs):
        if str(form).upper() in {"ABS-EE", "ABS-EE/A"}:
            out.append(
                {
                    "form": str(form),
                    "accession_number": str(acc),
                    "filing_date": str(fdate),
                    "primary_document": str(doc),
                }
            )
            if len(out) >= limit:
                break
    return out


def _retry_delay(attempt: int, retry_after: str | None, backoff: float) -> float:
    """Seconds to wait before retry ``attempt`` (0-based), honouring ``Retry-After``."""
    if retry_after:
        try:
            return min(max(float(retry_after.strip()), 0.0), MAX_RETRY_AFTER_SECONDS)
        except ValueError:
            pass  # an HTTP-date form is not supported; fall back to backoff
    return min(backoff * (2**attempt), MAX_RETRY_AFTER_SECONDS)


def get_with_retry(
    url: str,
    user_agent: str,
    timeout: float = 30.0,
    min_interval: float = DEFAULT_MIN_INTERVAL_SECONDS,
    max_retries: int = DEFAULT_MAX_RETRIES,
    backoff: float = DEFAULT_BACKOFF_SECONDS,
    sleep: Callable[[float], None] = time.sleep,
) -> bytes:
    """GET ``url`` with a *pre-validated* User-Agent, pacing and 429/5xx retry.

    Sleeps ``min_interval`` before every attempt; retries ``RETRY_STATUSES`` with
    exponential backoff, waiting at least ``Retry-After`` (capped) when sent. Other
    errors are raised immediately. Tests exercise this with a faked ``urlopen``.
    """
    validated = validate_user_agent(user_agent)
    req = urllib.request.Request(
        url,
        headers={"User-Agent": validated, "Accept-Encoding": "identity"},
        method="GET",
    )
    for attempt in range(max_retries + 1):
        if min_interval > 0:
            sleep(min_interval)
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:  # noqa: S310
                return resp.read()
        except urllib.error.HTTPError as exc:
            if exc.code not in RETRY_STATUSES or attempt >= max_retries:
                raise
            delay = _retry_delay(attempt, exc.headers.get("Retry-After") if exc.headers else None, backoff)
            log.warning("HTTP %s from %s; retry %d/%d in %.1fs", exc.code, url, attempt + 1, max_retries, delay)
            sleep(delay)
    raise AssertionError("unreachable")  # pragma: no cover


def fetch_bytes(
    url: str,
    user_agent: str | None = None,
    timeout: float = 30.0,
    min_interval: float = DEFAULT_MIN_INTERVAL_SECONDS,
) -> bytes:
    """Fetch raw bytes from SEC EDGAR using a validated ``CMBS_CONTACT`` User-Agent.

    Never called by tests; see :func:`get_with_retry` for pacing and retry behaviour.
    """
    return get_with_retry(url, resolve_user_agent(user_agent), timeout=timeout, min_interval=min_interval)


def build_index_url(cik: str | int, accession_number: str) -> str:
    """Build the filing-index JSON URL (``.../<accession>/index.json``)."""
    return build_exhibit_url(cik, accession_number, "index.json")


def pick_ex102(index_json: dict[str, Any]) -> str | None:
    """Choose the loan-level EX-102 asset-data XML from a filing ``index.json``.

    Rule (borrowed from abs-risk; **unverified for CMBS** until a live run): the largest
    ``.xml`` file whose name does not contain ``103``. The choice is logged. Returns
    ``None`` when the filing has no candidate.
    """
    items = index_json.get("directory", {}).get("item", [])
    candidates: list[tuple[int, str]] = []
    for item in items:
        name = str(item.get("name", ""))
        if not name.lower().endswith(".xml") or "103" in name:
            continue
        try:
            size = int(str(item.get("size", "0")).strip() or 0)
        except ValueError:
            size = 0
        candidates.append((size, name))
    if not candidates:
        log.warning("No EX-102 candidate in filing index")
        return None
    # Largest size wins; ties break on name so the choice is deterministic.
    size, name = max(candidates, key=lambda c: (c[0], c[1]))
    log.info("EX-102 choice: %s (%d bytes) of %d candidate(s)", name, size, len(candidates))
    return name


def search_abs_ee(query: str, getter: Getter, size: int = 100) -> tuple[list[tuple[str, str]], bytes]:
    """EDGAR full-text search restricted to ``forms=ABS-EE``.

    Returns ``(entities, raw_response)`` where ``entities`` is a sorted list of unique
    ``(cik, entity name)`` pairs. The endpoint's JSON shape (Elasticsearch ``hits``) is
    **unverified** until a live run; unknown shapes yield an empty list, never a guess.
    """
    qs = urllib.parse.urlencode({"q": query, "forms": "ABS-EE", "from": 0, "size": size})
    raw = getter(f"{SEC_FULLTEXT_URL}?{qs}")
    payload = json.loads(raw.decode("utf-8"))
    seen: dict[str, str] = {}
    for hit in payload.get("hits", {}).get("hits", []):
        src = hit.get("_source", {}) or {}
        ciks = src.get("ciks") or []
        names = src.get("display_names") or []
        for cik, name in zip(ciks, names):
            digits = re.sub(r"\D", "", str(cik))
            if digits:
                seen.setdefault(digits.zfill(10), re.sub(r"\s*\(CIK[^)]*\)\s*$", "", str(name)).strip())
    return sorted(seen.items()), raw


def fetch_submissions(cik: str | int, user_agent: str | None = None) -> dict[str, Any]:
    """Download the SEC submissions JSON for a CMBS issuing entity CIK."""
    raw = fetch_bytes(build_submissions_url(cik), user_agent=user_agent)
    return json.loads(raw.decode("utf-8"))


def download_exhibit(
    cik: str | int,
    accession_number: str,
    filename: str,
    dest_dir: str | Path,
    user_agent: str | None = None,
) -> Path:
    """Download an ABS-EE XML exhibit into ``dest_dir`` and return its local path."""
    url = build_exhibit_url(cik, accession_number, filename)
    payload = fetch_bytes(url, user_agent=user_agent)
    out_dir = Path(dest_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    safe_name = Path(filename).name
    out_path = out_dir / f"{normalize_cik(cik)}_{accession_number.replace('-', '')}_{safe_name}"
    out_path.write_bytes(payload)
    return out_path


def fetch_trust_filings(
    ciks: list[str | int],
    months: int,
    out_dir: str | Path,
    getter: Getter,
) -> list[dict[str, Any]]:
    """Fetch the last ``months`` ABS-EE EX-102 files for each CIK into ``out_dir``.

    Flow per trust: submissions JSON -> last N ABS-EE -> filing ``index.json`` ->
    :func:`pick_ex102` -> XML. Writes ``manifest.json`` (URL, size, SHA-256 per file)
    and returns its entries. A filing without an EX-102 candidate is recorded with
    ``file = None`` rather than skipped silently. The ``getter`` is injected so tests
    never touch the network.
    """
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    entries: list[dict[str, Any]] = []
    for cik in ciks:
        cik10 = normalize_cik(cik)
        subs = json.loads(getter(build_submissions_url(cik10)).decode("utf-8"))
        for filing in extract_abs_ee_filings(subs, limit=months):
            acc = filing["accession_number"]
            index = json.loads(getter(build_index_url(cik10, acc)).decode("utf-8"))
            name = pick_ex102(index)
            entry: dict[str, Any] = {
                "cik": cik10,
                "accession_number": acc,
                "filing_date": filing["filing_date"],
                "form": filing["form"],
                "file": None,
                "url": None,
                "size": None,
                "sha256": None,
            }
            if name is not None:
                url = build_exhibit_url(cik10, acc, name)
                payload = getter(url)
                dest = out / f"{cik10}_{acc.replace('-', '')}_{Path(name).name}"
                dest.write_bytes(payload)
                entry.update(
                    file=dest.name,
                    url=url,
                    size=len(payload),
                    sha256=hashlib.sha256(payload).hexdigest(),
                )
            entries.append(entry)
    (out / "manifest.json").write_text(json.dumps(entries, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    return entries
