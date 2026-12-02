"""Private mode, exercised with invented corpus documents in a temporary data folder."""

import json
import shutil
import subprocess
from pathlib import Path

import pytest
from test_agent import Scripted, final
from test_extract_oracle import OracleTransport

from lease_desk import private
from lease_desk.cli import main

ROOT = Path(__file__).resolve().parent.parent
CORPUS = ROOT / "corpus" / "pdf"


def test_refuses_a_folder_inside_a_git_repository(tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()
    subprocess.run(["git", "init", "-q", str(repo)], check=True)
    with pytest.raises(private.PrivateModeError, match="inside the git repository"):
        private.init(repo / "daten", allow_api=True)


def test_refuses_a_folder_inside_this_project():
    target = ROOT / "build" / "private-test"
    with pytest.raises(private.PrivateModeError):
        private.init(target, allow_api=False)
    assert not target.exists()  # nothing is created before the check


def test_init_layout_and_api_decision(tmp_path):
    ws = private.init(tmp_path / "data", allow_api=False)
    assert {p.name for p in ws.root.iterdir()} >= {"pdf", "index", "output", private.SETTINGS}
    assert not private.open_workspace(ws.root).api_allowed
    with pytest.raises(private.PrivateModeError, match="not allowed"):
        private.make_llm(private.open_workspace(ws.root), 1.0)
    created = json.loads((ws.root / private.SETTINGS).read_text(encoding="utf-8"))["created"]
    private.init(ws.root, allow_api=True)
    settings = json.loads((ws.root / private.SETTINGS).read_text(encoding="utf-8"))
    assert settings["api_allowed"] is True and settings["created"] == created


def test_workspace_from_environment(tmp_path, monkeypatch):
    private.init(tmp_path / "data", allow_api=False)
    monkeypatch.setenv(private.ENV_DIR, str(tmp_path / "data"))
    assert private.open_workspace().root == tmp_path / "data"
    monkeypatch.delenv(private.ENV_DIR)
    with pytest.raises(private.PrivateModeError, match="No data folder"):
        private.open_workspace()


@pytest.fixture
def workspace(tmp_path, monkeypatch):
    ws = private.init(tmp_path / "data", allow_api=True)
    for doc in ("D01", "D02", "D03", "D04", "D10"):
        source = next(CORPUS.glob(f"{doc}_*.pdf"))
        shutil.copy(source, ws.pdf / source.name)
    shutil.copy(ROOT / "corpus" / "index" / "beispielindex.csv", ws.index / "vpi.csv")
    monkeypatch.setattr(private, "make_transport", lambda: OracleTransport())
    monkeypatch.setenv(private.ENV_DIR, str(ws.root))
    return ws


def test_end_to_end_without_recordings_or_document_text(workspace, capsys):
    recordings_before = sorted(p.name for p in (ROOT / "recordings").rglob("*.json"))
    assert main(["private", "ingest"]) == 0
    assert main(["private", "extract"]) == 0
    out = capsys.readouterr().out
    assert "D10: amendment" in out and "5 documents extracted" in out
    # ids and counts only: no sentence from the contracts on the console
    assert "Musterhaus Grundbesitz" not in out and "Nettomiete" not in out
    assert not (workspace.root / "no-recordings").exists()
    assert sorted(p.name for p in (ROOT / "recordings").rglob("*.json")) == recordings_before
    assert workspace.ledger.exists() and workspace.db.exists()

    assert main(["private", "calendar", "--as-of", "2026-12-01"]) == 0
    out = capsys.readouterr().out
    assert "D04" in out and "Indexanpassung verlangen" in out
    assert (workspace.output / "termine.ics").read_bytes().startswith(b"BEGIN:VCALENDAR")

    assert main(["private", "review"]) == 0
    assert "values to clarify" in capsys.readouterr().out


def test_ask_runs_live_and_prints_verified_citations(workspace, capsys, monkeypatch):
    main(["private", "ingest"])
    main(["private", "extract"])
    capsys.readouterr()
    quote = "beträgt die monatliche Nettomiete ab dem 01.04.2023 4.920,30 EUR"
    monkeypatch.setattr(private, "make_transport", lambda: Scripted(
        [[final(value="4920.30", answer="4.920,30 EUR.",
                citations=[{"doc_id": "D02", "page": 1, "quote": quote}])]]))
    assert main(["private", "ask", "Welche Miete gilt für das Büro?"]) == 0
    out = capsys.readouterr().out
    assert "4920.30" in out and "[D02 S. 1, geprüft]" in out


def test_api_refused_without_consent(tmp_path, capsys, monkeypatch):
    private.init(tmp_path / "data", allow_api=False)
    monkeypatch.setenv(private.ENV_DIR, str(tmp_path / "data"))
    with pytest.raises(SystemExit, match="not allowed"):
        main(["private", "extract"])


def test_index_csv_in_download_formats(tmp_path):
    from lease_desk.rent_schedule import IndexSeries

    path = tmp_path / "vpi.csv"
    path.write_bytes("Jahr;Monat;Index\n2023;September;118,6\n2023;Oktober;118,9\n"
                     "10/2026;128,2\n2026-11;128,4\n".encode("cp1252"))
    values = IndexSeries.from_csv(path).values
    assert [str(values[m]) for m in ("2023-09", "2023-10", "2026-10", "2026-11")] == [
        "118.6", "118.9", "128.2", "128.4"]
