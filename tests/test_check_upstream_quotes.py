"""scripts/check_upstream_quotes.py, with the download replaced (no network)."""

from __future__ import annotations

import importlib.util
import sys
import urllib.error
from collections.abc import Callable
from email.message import Message
from pathlib import Path
from types import ModuleType

import pytest

ROOT = Path(__file__).resolve().parent.parent
SCRIPT = ROOT / "scripts" / "check_upstream_quotes.py"
PAGES = ("docs/en/session-time.md", "docs/ja/session-time.md")


def _load() -> ModuleType:
    spec = importlib.util.spec_from_file_location("check_upstream_quotes", SCRIPT)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


@pytest.fixture
def check(monkeypatch: pytest.MonkeyPatch) -> ModuleType:
    module = _load()
    monkeypatch.setattr(module, "fetch", _upstream(module))
    return module


def _upstream(module: ModuleType) -> Callable[[str], list[str]]:
    """A download that returns files holding exactly the expected lines."""

    def fetch(raw_url: str) -> list[str]:
        owner, repo, _commit, path = raw_url.removeprefix(
            "https://raw.githubusercontent.com/"
        ).split("/", 3)
        quotes = module.QUOTES[f"{owner}/{repo}", path]
        return [quotes.get(n, "") for n in range(1, max(quotes) + 1)]

    return fetch


def _copy(tmp_path: Path, old: str, new: str) -> str:
    text = (ROOT / PAGES[0]).read_text(encoding="utf-8")
    assert text.count(old) == 1
    copy = tmp_path / "session-time.md"
    copy.write_text(text.replace(old, new), encoding="utf-8")
    return str(copy)


def test_both_pages_are_checked_by_default(
    check: ModuleType, capsys: pytest.CaptureFixture[str]
) -> None:
    assert check.main([]) == 0
    out = capsys.readouterr().out
    assert "MISMATCH" not in out and "SKIP" not in out
    for name in PAGES:
        for line in (63, 390, 569, 577, 578):
            assert any(
                row.startswith("OK https://") and f" {line} ({name}:" in row
                for row in out.splitlines()
            ), (name, line)


@pytest.mark.parametrize(
    ("old", "new"),
    [
        pytest.param("usb_serial.c#L63)", "usb_serial.c#L64)", id="line-in-url"),
        pytest.param("[63](", "[64](", id="line-in-link-text"),
        pytest.param("lines 569–578]", "lines 569–579]", id="range-in-link-text"),
        pytest.param("#L569-L578", "#L569-L577", id="range-in-url"),
        pytest.param("PaulStoffregen/cores/blob/27adf000f85619481a47233bb977b64ac41f71d8"
                     "/teensy4/usb_serial.c#L63",
                     "PaulStoffregen/cores/blob/27adf000f85619481a47233bb977b64ac41f71d"
                     "/teensy4/usb_serial.c#L63", id="short-hash"),
        pytest.param("serial/serialposix.py#L569", "serial/serialposi.py#L569", id="path"),
        pytest.param("pyserial/pyserial/blob", "pyseria/pyserial/blob", id="owner"),
    ],
)
def test_one_changed_character_in_a_citation_is_a_mismatch(
    check: ModuleType,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    old: str,
    new: str,
) -> None:
    assert check.main([_copy(tmp_path, old, new)]) == 1
    assert "MISMATCH https://" in capsys.readouterr().out


def test_a_link_broken_beyond_recognition_is_a_mismatch(
    check: ModuleType, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    copy = _copy(tmp_path, "https://github.com/pyserial", "https://githab.com/pyserial")
    assert check.main([copy]) == 1
    assert "MISMATCH session-time.md does not cite pyserial/pyserial" in capsys.readouterr().out


def test_other_documents_may_cite_a_part_of_the_quotes(check: ModuleType, tmp_path: Path) -> None:
    doc = tmp_path / "notes.md"
    link = next(link for link in check.links(ROOT / PAGES[0]) if link.url.endswith("#L63"))
    doc.write_text(f"{link.url}\n", encoding="utf-8")
    assert check.main([str(doc)]) == 0


def test_changed_upstream_line_shows_both_texts(
    check: ModuleType, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    original = check.fetch

    def moved(raw_url: str) -> list[str]:
        return ["inserted above", *original(raw_url)]

    monkeypatch.setattr(check, "fetch", moved)
    assert check.main([]) == 1
    out = capsys.readouterr().out
    assert "MISMATCH" in out
    assert "want: " + check.QUOTES["PaulStoffregen/cores", "teensy4/usb_serial.c"][63] in out
    assert "got:  " in out


def test_line_past_the_end_of_the_file_is_a_mismatch(
    check: ModuleType, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(check, "fetch", lambda raw_url: ["only line"])
    assert check.main([]) == 1
    assert "(no such line)" in capsys.readouterr().out


def test_document_without_a_citation_is_a_mismatch(
    check: ModuleType, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    doc = tmp_path / "doc.md"
    doc.write_text(
        "See https://github.com/OperantKit/experiment-io/blob/main/README.md\n", encoding="utf-8"
    )
    assert check.main([str(doc)]) == 1
    assert "MISMATCH" in capsys.readouterr().out


def _http_error(code: int) -> urllib.error.HTTPError:
    return urllib.error.HTTPError("https://example.invalid", code, "x", Message(), None)


@pytest.mark.parametrize(
    "error",
    [
        urllib.error.URLError("no route to host"),
        TimeoutError("timed out"),
        _http_error(429),
        _http_error(503),
    ],
)
def test_no_network_is_a_skip(
    check: ModuleType,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    error: Exception,
) -> None:
    def fail(raw_url: str) -> list[str]:
        raise error

    monkeypatch.setattr(check, "fetch", fail)
    assert check.main([]) == 0
    out = capsys.readouterr().out
    assert "SKIP https://" in out
    assert "MISMATCH" not in out and not any(r.startswith("OK ") for r in out.splitlines())


@pytest.mark.parametrize("code", [404, 410])
def test_missing_commit_or_file_is_a_mismatch(
    check: ModuleType,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    code: int,
) -> None:
    def fail(raw_url: str) -> list[str]:
        raise _http_error(code)

    monkeypatch.setattr(check, "fetch", fail)
    assert check.main([]) == 1
    assert f"HTTP {code}" in capsys.readouterr().out


def test_each_file_is_downloaded_once(
    check: ModuleType, monkeypatch: pytest.MonkeyPatch
) -> None:
    original: Callable[[str], list[str]] = check.fetch
    seen: list[str] = []

    def counting(raw_url: str) -> list[str]:
        seen.append(raw_url)
        return original(raw_url)

    monkeypatch.setattr(check, "fetch", counting)
    assert check.main([]) == 0
    assert len(seen) == len(set(seen)) == 2
