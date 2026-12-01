"""The offline demo runs without key, network or embedding model."""

import pytest

from lease_desk import demo


@pytest.mark.skipif(not demo.VECTORS.exists(), reason="recorded vectors not present")
def test_demo_replays_without_api(capsys, monkeypatch):
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    monkeypatch.setenv("LEASE_DESK_KEYRING", "0")
    assert demo.run() == 0
    out = capsys.readouterr().out
    assert "no API call was made" in out
    assert "from D02" in out  # current office rent comes from the first amendment
    assert "30.09.2026" in out  # deadline calculator
    assert "Q37" in out and "2336.00" in out  # the planted 1,00 EUR did not win
