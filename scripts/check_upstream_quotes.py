#!/usr/bin/env python3
"""
Check that the upstream source lines cited in docs/*/session-time.md say what they are cited for.

Every link of the form ``https://github.com/<owner>/<repo>/blob/<commit>/<path>#L<n>``
(or ``#L<n>-L<m>``) is looked up in QUOTES, the file is downloaded from
raw.githubusercontent.com at that commit, and the cited lines are compared with
the expected text. Line numbers in the link text have to agree with the URL,
and each of the two pages has to cite every line in QUOTES.
Links to this organization's own repositories are ignored.

The links name a commit, so this checks the citation; it does not follow later
commits of the upstream file. After moving a citation to another commit or line,
update QUOTES to the line the sentence relies on.

    python scripts/check_upstream_quotes.py            # docs/en and docs/ja session-time.md
    python scripts/check_upstream_quotes.py FILE ...   # other documents

Exit status:
  0  -- no mismatch. Lines that could not be downloaded (no network, rate limit,
        server error) are reported as SKIP and do not count as a mismatch.
  1  -- a cited line differs, the file does not exist at that commit, a link has
        no commit hash or no entry in QUOTES, a document cites nothing, or one of the two pages
        does not cite a line in QUOTES.
"""

from __future__ import annotations

import http.client
import re
import sys
import urllib.error
import urllib.request
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DOCUMENTS = ("docs/en/session-time.md", "docs/ja/session-time.md")
OWN_ORGANIZATION = "OperantKit"
TIMEOUT_SECONDS = 20
MISSING_STATUS = (404, 410)

# (repository, path) -> line number -> expected text, whitespace included.
QUOTES: dict[tuple[str, str], dict[int, str]] = {
    ("PaulStoffregen/cores", "teensy4/usb_serial.c"): {
        63: "#define TRANSMIT_FLUSH_TIMEOUT\t75   /* in microseconds */",
        390: "\t\t\ttimer_start_oneshot();",
    },
    ("pyserial/pyserial", "serial/serialposix.py"): {
        569: "                ready, _, _ = select.select("
        "[self.fd, self.pipe_abort_read_r], [], [], timeout.time_left())",
        577: "                if not ready:",
        578: "                    break   # timeout",
    },
}

_LINK = re.compile(
    r"(?:\[(?P<label>[^\]]*)\]\()?"
    r"(?P<url>https://github\.com/(?P<owner>[^/\s]+)/[^/\s]+/blob/[^\s()\[\]<>\"']+)"
)
_PERMALINK = re.compile(
    r"https://github\.com/(?P<repo>[^/]+/[^/]+)/blob/(?P<commit>[0-9a-f]{40})/(?P<path>[^#]+)"
    r"#L(?P<first>\d+)(?:-L(?P<last>\d+))?"
)


# A line of a source file: repository, path, line number.
Line = tuple[str, str, int]
Download = Callable[[str], list[str] | Exception]


@dataclass(frozen=True)
class Link:
    where: str
    url: str
    label: str


@dataclass
class Report:
    counts: dict[str, int] = field(
        default_factory=lambda: {"OK": 0, "MISMATCH": 0, "SKIP": 0}
    )

    def add(self, status: str, message: str) -> None:
        self.counts[status] += 1
        print(f"{status} {message}")


def _name(document: Path) -> str:
    """The path from the repository root, or the file name of a document outside it."""
    if document.is_relative_to(ROOT):
        return document.relative_to(ROOT).as_posix()
    return document.name


def links(document: Path) -> Iterator[Link]:
    text = document.read_text(encoding="utf-8")
    for number, row in enumerate(text.split("\n"), start=1):
        for match in _LINK.finditer(row):
            if match["owner"] != OWN_ORGANIZATION:
                yield Link(
                    f"{_name(document)}:{number}", match["url"].rstrip(".,;"), match["label"] or ""
                )


def fetch(raw_url: str) -> list[str]:
    with urllib.request.urlopen(raw_url, timeout=TIMEOUT_SECONDS) as response:
        text = response.read().decode("utf-8", errors="replace")
    # Not splitlines(): it also splits at form feeds, which would shift line numbers.
    return [row.removesuffix("\r") for row in text.split("\n")]


def _label_numbers(label: str) -> list[int]:
    """Line numbers in the link text; file names in backticks are not numbers."""
    return [int(n) for n in re.findall(r"\d+", re.sub(r"`[^`]*`", "", label))]


def check_link(link: Link, download: Download, report: Report) -> set[Line]:
    """Report on one link and return the lines of QUOTES it cites."""
    permalink = _PERMALINK.fullmatch(link.url)
    if permalink is None:
        report.add("MISMATCH", f"{link.url} ({link.where}) no 40-digit commit or no #L line")
        return set()
    repo, path = permalink["repo"], permalink["path"]
    first = int(permalink["first"])
    last = int(permalink["last"] or first)
    numbers = _label_numbers(link.label)
    if numbers and numbers != sorted({first, last}):
        report.add("MISMATCH", f"{link.url} ({link.where}) link text says {link.label!r}")
        return set()
    quotes = QUOTES.get((repo, path), {})
    if first not in quotes or last not in quotes:
        report.add("MISMATCH", f"{link.url} ({link.where}) no expected text in QUOTES")
        return set()
    cited = [n for n in sorted(quotes) if first <= n <= last]
    lines = {(repo, path, n) for n in cited}

    result = download(f"https://raw.githubusercontent.com/{repo}/{permalink['commit']}/{path}")
    if isinstance(result, urllib.error.HTTPError) and result.code in MISSING_STATUS:
        report.add("MISMATCH", f"{link.url} ({link.where}) HTTP {result.code}")
        return lines
    if isinstance(result, Exception):
        report.add("SKIP", f"{link.url} ({link.where}) {result}")
        return lines
    for number in cited:
        actual = result[number - 1] if number <= len(result) else "(no such line)"
        if actual == quotes[number]:
            report.add("OK", f"{link.url} {number} ({link.where})")
        else:
            report.add(
                "MISMATCH",
                f"{link.url} {number} ({link.where})\n  want: {quotes[number]}\n  got:  {actual}",
            )
    return lines


def _all_lines() -> set[Line]:
    return {(repo, path, n) for (repo, path), quotes in QUOTES.items() for n in quotes}


def main(argv: list[str]) -> int:
    documents = [Path(a) for a in argv] or [ROOT / name for name in DOCUMENTS]
    cache: dict[str, list[str] | Exception] = {}

    def download(raw_url: str) -> list[str] | Exception:
        if raw_url not in cache:
            try:
                cache[raw_url] = fetch(raw_url)
            except (OSError, http.client.HTTPException) as error:
                # URLError, HTTPError and timeouts are all OSError.
                cache[raw_url] = error
        return cache[raw_url]

    report = Report()
    for document in documents:
        found = list(links(document))
        if not found:
            report.add("MISMATCH", f"{_name(document)} cites no upstream source")
        cited: set[Line] = set()
        for link in found:
            cited |= check_link(link, download, report)
        if document.name in {Path(name).name for name in DOCUMENTS}:
            for repo, path, number in sorted(_all_lines() - cited):
                report.add("MISMATCH", f"{_name(document)} does not cite {repo} {path} {number}")
    print(", ".join(f"{count} {status.lower()}" for status, count in report.counts.items()))
    return 1 if report.counts["MISMATCH"] else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
