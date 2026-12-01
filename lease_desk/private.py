"""Private mode: the tool on real contracts.

Rules, enforced in code:
  - The data folder must not lie inside a git repository (checked on every command), so
    real contracts cannot end up in a commit by accident.
  - Model calls run in "live" mode only: nothing is recorded, no document text is written
    anywhere except the database in the data folder.
  - Console output and the cost ledger contain document ids, counts, dates and amounts,
    never page text. (The review command shows quotes on request, on screen only.)
  - API calls are refused unless the folder was initialised with --allow-api, which
    records the owner's decision that contract texts may be sent to the Anthropic API.

Layout of the data folder:
    pdf/                 the contracts (PDF), put there by the owner
    photos/              or phone photos: one subfolder per document, one photo per page
    photos-pdf/          image-only PDFs made from photos/ by ingest (text comes at extract)
    index/               index series as CSV (e.g. downloaded consumer price index)
    output/              calendar files and other results
    lease-desk.db        database (text, chunks, vectors, verified terms)
    cost_ledger.jsonl    cost of every API call
    lease-desk-private.json   settings, including the API decision
"""

from __future__ import annotations

import json
import os
import subprocess
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

SETTINGS = "lease-desk-private.json"
ENV_DIR = "LEASE_DESK_PRIVATE_DIR"
REPO_ROOT = Path(__file__).resolve().parent.parent


class PrivateModeError(RuntimeError):
    pass


def inside_git_repo(path: Path) -> Path | None:
    """The repository root that contains `path`, or None."""
    path = path.resolve()
    for parent in (path, *path.parents):
        if (parent / ".git").exists():
            return parent
    try:
        out = subprocess.run(["git", "-C", str(path), "rev-parse", "--show-toplevel"],
                             capture_output=True, text=True, timeout=10)
    except (OSError, subprocess.TimeoutExpired):
        return None
    return Path(out.stdout.strip()) if out.returncode == 0 and out.stdout.strip() else None


@dataclass(frozen=True)
class Workspace:
    root: Path
    api_allowed: bool

    @property
    def db(self) -> Path:
        return self.root / "lease-desk.db"

    @property
    def pdf(self) -> Path:
        return self.root / "pdf"

    @property
    def photos(self) -> Path:
        return self.root / "photos"

    @property
    def photos_pdf(self) -> Path:
        return self.root / "photos-pdf"

    @property
    def index(self) -> Path:
        return self.root / "index"

    @property
    def output(self) -> Path:
        return self.root / "output"

    @property
    def ledger(self) -> Path:
        return self.root / "cost_ledger.jsonl"


def _check_location(root: Path) -> None:
    repo = inside_git_repo(root)
    if repo is not None:
        raise PrivateModeError(f"{root} lies inside the git repository {repo}. Choose a folder "
                               "outside every repository for real contracts.")
    resolved = root.resolve()
    if resolved == REPO_ROOT or REPO_ROOT in resolved.parents:
        raise PrivateModeError(f"{root} lies inside the lease-desk folder.")


def init(root: Path, allow_api: bool) -> Workspace:
    root = Path(root)
    _check_location(root)  # before creating anything
    root.mkdir(parents=True, exist_ok=True)
    for sub in ("pdf", "photos", "index", "output"):
        (root / sub).mkdir(exist_ok=True)
    settings_path = root / SETTINGS
    settings = (json.loads(settings_path.read_text(encoding="utf-8"))
                if settings_path.exists() else {"created": _now()})
    settings["api_allowed"] = bool(allow_api)
    settings["api_decision_recorded"] = _now()
    settings_path.write_text(json.dumps(settings, indent=2) + "\n", encoding="utf-8")
    return Workspace(root, bool(allow_api))


def open_workspace(root: Path | None = None) -> Workspace:
    raw = root or os.environ.get(ENV_DIR)
    if not raw:
        raise PrivateModeError(f"No data folder. Pass --dir or set {ENV_DIR}.")
    root = Path(raw)
    settings_path = root / SETTINGS
    if not settings_path.exists():
        raise PrivateModeError(f"{root} is not initialised. Run: lease-desk private init {root}")
    _check_location(root)
    settings = json.loads(settings_path.read_text(encoding="utf-8"))
    return Workspace(root, bool(settings.get("api_allowed")))


def make_transport():
    """The real API client. Separate function so tests can replace it."""
    from lease_desk.llm import AnthropicTransport

    return AnthropicTransport()


def make_llm(workspace: Workspace, max_usd: float):
    """A live LLM: no recordings, ledger in the data folder, refused without API consent."""
    from lease_desk.llm import LLM, Budget, CostLedger

    if not workspace.api_allowed:
        raise PrivateModeError("API calls are not allowed for this data folder. Run "
                               "'lease-desk private init <dir> --allow-api' once you have "
                               "decided that contract texts may be sent to the Anthropic API.")
    ledger = CostLedger(workspace.ledger)
    return LLM(mode="live", recordings=workspace.root / "no-recordings", ledger=ledger,
               budget=Budget(max_usd, ledger.total() + max_usd), transport=make_transport(),
               run_id=f"private-{_now()}")


def _now() -> str:
    return datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
