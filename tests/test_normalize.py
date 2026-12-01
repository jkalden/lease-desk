import pytest

from lease_desk.normalize import normalize, quote_on_page

LOW_QUOTE, HIGH_QUOTE = chr(0x201E), chr(0x201C)
EN_DASH, NBSP, SHY = chr(0x2013), chr(0x00A0), chr(0x00AD)


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("Die Nettokalt-\nmiete beträgt", "Die Nettokaltmiete beträgt"),
        ("nach den gesetz- \n lichen Bestimmungen", "nach den gesetzlichen Bestimmungen"),
        ("Büro-\nund Sozialfläche", "Büro- und Sozialfläche"),
        (f"Kündigungs{SHY}frist", "Kündigungsfrist"),
        (f"{LOW_QUOTE}Option{HIGH_QUOTE}{NBSP}{EN_DASH} Anlage", '"Option" - Anlage'),
        ("  viele \t Leer\r\nzeichen  ", "viele Leer zeichen"),
        ("Zeile endet mit Strich-\nDann groß", "Zeile endet mit Strich- Dann groß"),
        ("312,40 m²", "312,40 m2"),
    ],
)
def test_normalize(raw, expected):
    assert normalize(raw) == expected


def test_case_is_preserved():
    assert normalize("Miete") != normalize("miete")


def test_quote_on_page():
    page = "Die monatliche Nettomiete beträgt\n4.686,00 EUR (in Worten: ...)"
    assert quote_on_page("Nettomiete beträgt 4.686,00 EUR", page)
    assert not quote_on_page("Nettomiete beträgt 4.868,00 EUR", page)
    assert not quote_on_page("4.686,00 EUR", page)  # too short to prove anything
