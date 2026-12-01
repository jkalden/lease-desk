"""Samples are assembled at runtime so this file itself never matches the scanner."""

import importlib.util
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
_spec = importlib.util.spec_from_file_location("check_pii", ROOT / "scripts" / "check_pii.py")
check_pii = importlib.util.module_from_spec(_spec)
sys.modules["check_pii"] = check_pii  # dataclasses look the module up here
_spec.loader.exec_module(check_pii)

AT = "@"
# Well-known documentation IBAN body, split so the source line itself never matches.
IBAN_BODY = " ".join(["3704", "0044", "0532", "0130", "00"])


def kinds(text, denylist=None):
    return [f.kind for f in check_pii.scan_text(text, denylist=denylist)]


@pytest.mark.parametrize(
    "address",
    [
        "verwaltung" + AT + "kontor-nord.example",
        "info" + AT + "example.com",
        "62856912+jkalden" + AT + "users.noreply.github.com",
        "x" + AT + "hausverwaltung.test",
        "noreply" + AT + "anthropic.com",
    ],
)
def test_allowed_emails(address):
    assert kinds(f"Kontakt: {address}") == []


@pytest.mark.parametrize(
    "address",
    ["max.muster" + AT + "gmail.com", "a" + AT + "firma.de", "b" + AT + "example.com.evil.org",
     "jemand" + AT + "anthropic.com"],
)
def test_real_looking_emails_fail(address):
    assert kinds(f"Kontakt: {address}") == ["email"]


def test_iban_with_valid_checksum_fails():
    assert kinds(f"Kaution auf DE89 {IBAN_BODY}") == ["iban"]


def test_iban_with_bad_checksum_passes():
    assert kinds(f"Konto DE00 {IBAN_BODY}") == []


@pytest.mark.parametrize(
    "number",
    ["+49 " + "30 1234567", "0049 " + "89 7654321", "030" + "/1234567", "0221 " + "123 456 78"],
)
def test_phone_numbers_fail(number):
    assert kinds(f"Tel. {number}") == ["phone"]


@pytest.mark.parametrize(
    "text",
    [
        "Mietbeginn 01.03.2024, Miete 1.250,00 EUR",
        "PLZ 00000 Musterstadt",
        "sha256 0a1b2c3d4e5f60718293a4b5c6d7e8f9",
        "Version 0.17.6, Fläche 245,5 m²",
        "Laufzeit 2024-03-01 bis 2029-02-28",
        '"wrong_among_auto_accepted": 0.007462686567164179,',
    ],
)
def test_ordinary_contract_text_passes(text):
    assert kinds(text) == []


def test_denylist_is_case_insensitive_and_masked():
    findings = check_pii.scan_text("Mieter: ACME Echtname GmbH", denylist=["acme echtname"])
    assert [f.kind for f in findings] == ["denylist"]
    assert "acme" not in str(findings[0]).lower()


def test_denylist_inside_repo_is_rejected(tmp_path):
    inside = tmp_path / "deny.txt"
    inside.write_text("x\n", encoding="utf-8")
    with pytest.raises(SystemExit):
        check_pii.load_denylist(tmp_path, {check_pii.DENYLIST_ENV: str(inside)})


def test_denylist_outside_repo_is_loaded(tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()
    deny = tmp_path / "deny.txt"
    deny.write_text("# comment\nErster Begriff\n\nZweiter\n", encoding="utf-8")
    assert check_pii.load_denylist(repo, {check_pii.DENYLIST_ENV: str(deny)}) == [
        "Erster Begriff",
        "Zweiter",
    ]


def test_cli_on_explicit_files(tmp_path):
    clean = tmp_path / "clean.txt"
    clean.write_text("Musterstadt, Kontor Nord GmbH (fiktiv)\n", encoding="utf-8")
    dirty = tmp_path / "dirty.txt"
    dirty.write_text("mail " + "jemand" + AT + "web.de\n", encoding="utf-8")
    script = ROOT / "scripts" / "check_pii.py"
    ok = subprocess.run([sys.executable, str(script), str(clean)], capture_output=True, text=True)
    bad = subprocess.run([sys.executable, str(script), str(dirty)], capture_output=True, text=True)
    assert ok.returncode == 0, ok.stdout
    assert bad.returncode == 1
    assert "web.de" not in bad.stdout
