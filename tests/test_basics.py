import sqlite3
import subprocess
import sys

import pytest

import lease_desk
from lease_desk.cli import main


def test_version_flag(capsys):
    with pytest.raises(SystemExit) as exc:
        main(["--version"])
    assert exc.value.code == 0
    assert lease_desk.__version__ in capsys.readouterr().out


def test_module_entry_point():
    out = subprocess.run(
        [sys.executable, "-m", "lease_desk", "--version"],
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=True,
    )
    assert out.stdout.startswith("lease-desk ")


@pytest.mark.parametrize(
    ("tokenizer", "query"),
    [("unicode61 remove_diacritics 2", "kundigungsfrist"), ("trigram", "ndigungsfr")],
)
def test_sqlite_has_fts5(tokenizer, query):
    con = sqlite3.connect(":memory:")
    try:
        con.execute(f"CREATE VIRTUAL TABLE t USING fts5(body, tokenize='{tokenizer}')")
        con.execute("INSERT INTO t VALUES (?)", ("Die Kündigungsfrist beträgt sechs Monate.",))
        con.execute("INSERT INTO t VALUES (?)", ("Die Kaution beträgt drei Monatsmieten.",))
        hits = con.execute("SELECT body FROM t WHERE t MATCH ?", (query,)).fetchall()
    finally:
        con.close()
    assert len(hits) == 1
    assert "sechs Monate" in hits[0][0]
