"""Offline tests for retry/backoff, EX-102 selection, discovery and the fetch pipeline.

Every HTTP call here goes through an injected fake getter or a faked ``urlopen``;
nothing touches the network.
"""

from __future__ import annotations

import hashlib
import io
import json
import urllib.error
import urllib.request
from email.message import Message
from pathlib import Path

import pytest

from cmbs_distress import cli, ingest
from cmbs_distress.ingest import (
    build_index_url,
    fetch_trust_filings,
    pick_ex102,
    search_abs_ee,
)

FIX = Path(__file__).parent / "fixtures"
EDGAR = FIX / "edgar"
TAPE = (FIX / "synthetic_cmbs_absee.xml").read_bytes()
CIK = "0001234567"


@pytest.fixture(autouse=True)
def _block_all_network(monkeypatch: pytest.MonkeyPatch):
    def _forbid(*args, **kwargs):
        raise AssertionError("Tests must NEVER perform live HTTP requests to SEC EDGAR")

    monkeypatch.setattr(urllib.request, "urlopen", _forbid)


def _load(name: str) -> dict:
    return json.loads((EDGAR / name).read_text(encoding="utf-8"))


class FakeGetter:
    """Maps URL -> bytes and records every request."""

    def __init__(self, routes: dict[str, bytes]):
        self.routes = routes
        self.calls: list[str] = []

    def __call__(self, url: str) -> bytes:
        self.calls.append(url)
        if url not in self.routes:
            raise AssertionError(f"unexpected URL {url}")
        return self.routes[url]


def _routes() -> dict[str, bytes]:
    routes = {
        ingest.build_submissions_url(CIK): (EDGAR / "submissions_0001234567.json").read_bytes(),
    }
    for acc in ("0001234567-26-000030", "0001234567-26-000020", "0001234567-26-000010"):
        routes[build_index_url(CIK, acc)] = (EDGAR / "index_with_ex102.json").read_bytes()
        routes[ingest.build_exhibit_url(CIK, acc, "ex102_assetdata.xml")] = TAPE
    return routes


# --- pick_ex102 ---------------------------------------------------------------------------


def test_pick_ex102_takes_largest_xml_without_103():
    assert pick_ex102(_load("index_with_ex102.json")) == "ex102_assetdata.xml"


def test_pick_ex102_none_when_no_candidate():
    assert pick_ex102(_load("index_no_xml.json")) is None
    assert pick_ex102({}) is None


def test_pick_ex102_logs_choice(caplog: pytest.LogCaptureFixture):
    with caplog.at_level("INFO", logger="cmbs_distress.ingest"):
        pick_ex102(_load("index_with_ex102.json"))
    assert "EX-102 choice: ex102_assetdata.xml" in caplog.text


def test_build_index_url():
    assert (
        build_index_url(CIK, "0001234567-26-000030")
        == "https://www.sec.gov/Archives/edgar/data/1234567/000123456726000030/index.json"
    )


# --- discovery ----------------------------------------------------------------------------


def test_search_abs_ee_dedupes_and_strips_cik_suffix():
    raw = (EDGAR / "search_abs_ee.json").read_bytes()
    getter = FakeGetter({})

    def get(url: str) -> bytes:
        getter.calls.append(url)
        return raw

    entities, saved = search_abs_ee("Example Mortgage Trust", get)
    assert entities == [
        ("0001111111", "Sample Trust 2025-B5"),
        ("0001234567", "Example Mortgage Trust 2026-C1"),
        ("0007654321", "Sample Depositor LLC"),
    ]
    assert saved == raw
    assert "forms=ABS-EE" in getter.calls[0]
    assert getter.calls[0].startswith("https://efts.sec.gov/LATEST/search-index?")


def test_search_abs_ee_unknown_shape_returns_nothing():
    entities, _ = search_abs_ee("x", lambda url: b'{"unexpected": true}')
    assert entities == []


# --- fetch pipeline -----------------------------------------------------------------------


def test_fetch_trust_filings_writes_files_and_manifest(tmp_path: Path):
    getter = FakeGetter(_routes())
    entries = fetch_trust_filings([1234567], months=3, out_dir=tmp_path, getter=getter)

    assert [e["accession_number"] for e in entries] == [
        "0001234567-26-000030",
        "0001234567-26-000020",
        "0001234567-26-000010",
    ]
    first = entries[0]
    assert first["sha256"] == hashlib.sha256(TAPE).hexdigest()
    assert first["size"] == len(TAPE)
    assert first["url"].endswith("/000123456726000030/ex102_assetdata.xml")
    assert (tmp_path / first["file"]).read_bytes() == TAPE
    manifest = json.loads((tmp_path / "manifest.json").read_text(encoding="utf-8"))
    assert manifest == entries
    # 10-D filing is ignored; only ABS-EE accessions were indexed.
    assert not any("000029" in url for url in getter.calls)


def test_fetch_trust_filings_respects_months(tmp_path: Path):
    entries = fetch_trust_filings([CIK], months=1, out_dir=tmp_path, getter=FakeGetter(_routes()))
    assert len(entries) == 1


def test_fetch_trust_filings_records_missing_ex102(tmp_path: Path):
    routes = _routes()
    routes[build_index_url(CIK, "0001234567-26-000030")] = (EDGAR / "index_no_xml.json").read_bytes()
    entries = fetch_trust_filings([CIK], months=1, out_dir=tmp_path, getter=FakeGetter(routes))
    assert entries[0]["file"] is None and entries[0]["sha256"] is None


def test_fetched_files_parse_with_the_existing_pipeline(tmp_path: Path):
    entries = fetch_trust_filings([CIK], months=1, out_dir=tmp_path, getter=FakeGetter(_routes()))
    out_html = tmp_path / "out" / "index.html"
    rc = cli.main(["build", "-i", str(tmp_path / entries[0]["file"]), "-o", str(out_html)])
    assert rc == 0 and out_html.exists()


# --- CLI ----------------------------------------------------------------------------------


def test_cli_fetch_with_injected_getter(tmp_path: Path, capsys: pytest.CaptureFixture[str]):
    rc = cli.main(
        ["fetch", "--cik", CIK, "--months", "2", "--out", str(tmp_path)],
        getter=FakeGetter(_routes()),
    )
    assert rc == 0
    assert "Fetched 2 EX-102 file(s)" in capsys.readouterr().out
    assert (tmp_path / "manifest.json").exists()


def test_cli_discover_with_injected_getter(tmp_path: Path, capsys: pytest.CaptureFixture[str]):
    raw = (EDGAR / "search_abs_ee.json").read_bytes()
    rc = cli.main(["discover", "--query", "Example", "--out", str(tmp_path)], getter=lambda url: raw)
    out = capsys.readouterr().out
    assert rc == 0
    assert "0001234567\tExample Mortgage Trust 2026-C1" in out
    assert (tmp_path / "discover_response.json").read_bytes() == raw


def test_cli_live_commands_require_contact(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys):
    monkeypatch.delenv("CMBS_CONTACT", raising=False)
    assert cli.main(["fetch", "--cik", CIK, "--out", str(tmp_path)]) == 1
    assert cli.main(["discover", "--query", "x", "--out", str(tmp_path)]) == 1
    assert "CMBS_CONTACT" in capsys.readouterr().err


def test_cli_rejects_bad_months(tmp_path: Path):
    assert cli.main(["fetch", "--cik", CIK, "--months", "0", "--out", str(tmp_path)], getter=FakeGetter({})) == 1


# --- retry / backoff (urlopen faked, no sleeping) -----------------------------------------


def _http_error(code: int, retry_after: str | None = None) -> urllib.error.HTTPError:
    headers = Message()
    if retry_after is not None:
        headers["Retry-After"] = retry_after
    return urllib.error.HTTPError("https://example.org/x", code, "err", headers, io.BytesIO(b""))


class _Resp:
    def __init__(self, body: bytes):
        self.body = body

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def read(self) -> bytes:
        return self.body


def _script_urlopen(monkeypatch: pytest.MonkeyPatch, outcomes: list):
    calls: list[int] = []

    def fake(req, timeout=None):
        calls.append(1)
        out = outcomes.pop(0)
        if isinstance(out, Exception):
            raise out
        return _Resp(out)

    monkeypatch.setattr(urllib.request, "urlopen", fake)
    return calls


UA = "cmbs-office-distress maintainer@example.com"


def test_retry_honours_retry_after_then_succeeds(monkeypatch: pytest.MonkeyPatch):
    calls = _script_urlopen(monkeypatch, [_http_error(429, "7"), b"ok"])
    sleeps: list[float] = []
    body = ingest.get_with_retry("https://example.org/x", UA, sleep=sleeps.append)
    assert body == b"ok" and len(calls) == 2
    assert 7.0 in sleeps  # Retry-After honoured
    assert sleeps.count(ingest.DEFAULT_MIN_INTERVAL_SECONDS) == 2  # pacing before each attempt


def test_retry_exponential_backoff_on_5xx(monkeypatch: pytest.MonkeyPatch):
    _script_urlopen(monkeypatch, [_http_error(503), _http_error(500), b"ok"])
    sleeps: list[float] = []
    ingest.get_with_retry("https://example.org/x", UA, backoff=1.0, sleep=sleeps.append)
    waits = [s for s in sleeps if s != ingest.DEFAULT_MIN_INTERVAL_SECONDS]
    assert waits == [1.0, 2.0]


def test_retry_gives_up_after_max_retries(monkeypatch: pytest.MonkeyPatch):
    calls = _script_urlopen(monkeypatch, [_http_error(503) for _ in range(3)])
    with pytest.raises(urllib.error.HTTPError):
        ingest.get_with_retry("https://example.org/x", UA, max_retries=2, sleep=lambda s: None)
    assert len(calls) == 3


def test_no_retry_on_404(monkeypatch: pytest.MonkeyPatch):
    calls = _script_urlopen(monkeypatch, [_http_error(404)])
    with pytest.raises(urllib.error.HTTPError):
        ingest.get_with_retry("https://example.org/x", UA, sleep=lambda s: None)
    assert len(calls) == 1


def test_retry_after_is_capped(monkeypatch: pytest.MonkeyPatch):
    _script_urlopen(monkeypatch, [_http_error(429, "99999"), b"ok"])
    sleeps: list[float] = []
    ingest.get_with_retry("https://example.org/x", UA, sleep=sleeps.append)
    assert max(sleeps) == ingest.MAX_RETRY_AFTER_SECONDS


def test_bad_user_agent_rejected_before_any_request(monkeypatch: pytest.MonkeyPatch):
    calls = _script_urlopen(monkeypatch, [b"never"])
    with pytest.raises(ValueError):
        ingest.get_with_retry("https://example.org/x", "no-email-here", sleep=lambda s: None)
    assert calls == []
