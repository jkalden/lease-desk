"""Fail if a file that git would commit looks like it holds personal data.

Checks every tracked and untracked-but-not-ignored file for:
  - e-mail addresses outside reserved example domains and GitHub noreply addresses
  - IBANs with a valid checksum
  - phone numbers in German or international notation
  - entries of a private denylist (path in LEASE_DESK_DENYLIST, must live outside the repo)

Findings are printed masked, so the output itself does not leak what it found.
Standard library only, so CI can run it without installing the project.

Usage: python scripts/check_pii.py [FILE ...]
"""

from __future__ import annotations

import argparse
import os
import re
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path

EMAIL_RE = re.compile(r"[A-Za-z0-9._%+-]+@([A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)*\.[A-Za-z]{2,})")
IBAN_RE = re.compile(r"\b([A-Z]{2}\d{2}(?: ?[A-Z0-9]{4}){2,7}(?: ?[A-Z0-9]{1,3})?)\b")
PHONE_RE = re.compile(
    r"(?:(?<![\w+.,])(?:\+|00)[1-9]\d{0,2}[ /-]?\(?0?\)?\d{2,5}[ /-]?\d{3,}(?:[ -]\d{2,})*"
    r"|(?<![\w.,])0\d{2,5}[ /-]\d{3,}(?:[ -]\d{2,})*)"
)

# RFC 2606 / RFC 6761 reserved names, plus GitHub noreply.
NOREPLY = "users.noreply.github.com"
ALLOWED_DOMAIN_SUFFIXES = (".example", ".test", ".invalid", ".localhost", "." + NOREPLY)
ALLOWED_DOMAINS = {"example", "example.com", "example.net", "example.org", NOREPLY}
# Functional addresses that are not personal data (commit co-author line).
ALLOWED_ADDRESSES = {"noreply@anthropic.com"}

DENYLIST_ENV = "LEASE_DESK_DENYLIST"

# Font binaries carry no document data, and their glyph tables produce random matches.
SKIP_SUFFIXES = {".ttf", ".otf", ".woff", ".woff2"}


@dataclass(frozen=True)
class Finding:
    path: str
    line: int
    kind: str
    masked: str

    def __str__(self) -> str:
        return f"{self.path}:{self.line}: {self.kind}: {self.masked}"


def _mask(value: str) -> str:
    value = value.strip()
    if len(value) <= 4:
        return "*" * len(value)
    return value[:2] + "*" * (len(value) - 4) + value[-2:]


def _domain_allowed(domain: str) -> bool:
    domain = domain.lower()
    return domain in ALLOWED_DOMAINS or domain.endswith(ALLOWED_DOMAIN_SUFFIXES)


def iban_checksum_ok(candidate: str) -> bool:
    iban = candidate.replace(" ", "")
    if not 15 <= len(iban) <= 34:
        return False
    rearranged = iban[4:] + iban[:4]
    digits = "".join(str(int(ch, 36)) for ch in rearranged)
    return int(digits) % 97 == 1


def _digit_count(text: str) -> int:
    return sum(ch.isdigit() for ch in text)


def scan_text(text: str, path: str = "<text>", denylist: list[str] | None = None) -> list[Finding]:
    findings: list[Finding] = []
    lowered_terms = [(i, term.lower()) for i, term in enumerate(denylist or [], start=1)]
    for lineno, line in enumerate(text.splitlines(), start=1):
        for match in EMAIL_RE.finditer(line):
            if match.group(0).lower() in ALLOWED_ADDRESSES:
                continue
            if not _domain_allowed(match.group(1)):
                findings.append(Finding(path, lineno, "email", _mask(match.group(0))))
        iban_spans = []
        for match in IBAN_RE.finditer(line):
            iban_spans.append(match.span(1))
            if iban_checksum_ok(match.group(1)):
                findings.append(Finding(path, lineno, "iban", _mask(match.group(1))))
        for match in PHONE_RE.finditer(line):
            # Digit groups inside an IBAN-shaped string are not a phone number.
            inside_iban = any(s < match.end() and match.start() < e for s, e in iban_spans)
            if not inside_iban and _digit_count(match.group(0)) >= 8:
                findings.append(Finding(path, lineno, "phone", _mask(match.group(0))))
        lowered = line.lower()
        for index, term in lowered_terms:
            if term in lowered:
                findings.append(Finding(path, lineno, "denylist", f"entry #{index}"))
    return findings


def load_denylist(repo_root: Path, environ: dict[str, str] | None = None) -> list[str]:
    env = os.environ if environ is None else environ
    raw = env.get(DENYLIST_ENV, "").strip()
    if not raw:
        return []
    path = Path(raw).resolve()
    if path.is_relative_to(repo_root.resolve()):
        raise SystemExit(f"{DENYLIST_ENV} points inside the repository. Keep it outside.")
    lines = path.read_text(encoding="utf-8").splitlines()
    return [entry.strip() for entry in lines if entry.strip() and not entry.startswith("#")]


def git_files(repo_root: Path) -> list[Path]:
    out = subprocess.run(
        ["git", "ls-files", "-z", "--cached", "--others", "--exclude-standard"],
        cwd=repo_root,
        capture_output=True,
        check=True,
    ).stdout
    names = sorted({name for name in out.decode("utf-8").split("\0") if name})
    return [repo_root / name for name in names]


def read_for_scan(path: Path) -> str:
    data = path.read_bytes()
    if b"\0" in data:
        # Binary (PDF, PNG): scan the raw bytes; uncompressed PDF text is visible this way.
        return data.decode("latin-1")
    return data.decode("utf-8", errors="replace")


def scan_files(paths: list[Path], repo_root: Path, denylist: list[str]) -> list[Finding]:
    findings: list[Finding] = []
    for path in paths:
        if not path.is_file() or path.suffix.lower() in SKIP_SUFFIXES:
            continue
        try:
            rel = path.resolve().relative_to(repo_root.resolve()).as_posix()
        except ValueError:
            rel = path.as_posix()
        findings.extend(scan_text(read_for_scan(path), rel, denylist))
    return findings


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("files", nargs="*", type=Path, help="files to scan (default: git files)")
    parser.add_argument("--root", type=Path, default=Path(__file__).resolve().parent.parent)
    args = parser.parse_args(argv)

    repo_root: Path = args.root
    denylist = load_denylist(repo_root)
    paths = args.files or git_files(repo_root)
    findings = scan_files(paths, repo_root, denylist)

    for finding in findings:
        print(finding)
    status = "FAIL" if findings else "ok"
    print(
        f"check_pii: {status}, {len(paths)} files, {len(findings)} findings, "
        f"denylist entries: {len(denylist)}"
    )
    return 1 if findings else 0


if __name__ == "__main__":
    sys.exit(main())
