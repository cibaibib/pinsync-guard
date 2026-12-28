"""Workspace copy isolation and SHA-256 master integrity verification."""

import hashlib
import shutil
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path


@dataclass
class WorkspaceSnapshot:
    """Snapshot of the master project directory and its isolated workspace copy."""

    master_dir: Path
    copy_dir: Path
    run_dir: Path
    file_hashes: dict[str, str]


def _compute_dir_hashes(root: Path) -> dict[str, str]:
    """Compute SHA-256 hex digests for all files under root, keyed by relative POSIX path."""
    hashes: dict[str, str] = {}
    for file_path in sorted(root.rglob("*")):
        if file_path.is_file():
            rel = file_path.relative_to(root).as_posix()
            hashes[rel] = hashlib.sha256(file_path.read_bytes()).hexdigest()
    return hashes


def prepare_workspace_copy(master_dir: Path, runs_root: Path) -> WorkspaceSnapshot:
    """Copy master_dir into runs/<timestamp>/workspace_copy and record master SHA-256 hashes."""
    master = Path(master_dir).resolve()
    if not master.exists() or not master.is_dir():
        raise FileNotFoundError(f"Master project directory not found: {master}")

    file_hashes = _compute_dir_hashes(master)
    timestamp = datetime.now().strftime("%Y%m%d_%H%M%S_%f")
    run_dir = Path(runs_root) / timestamp
    copy_dir = run_dir / "workspace_copy"
    run_dir.mkdir(parents=True, exist_ok=True)
    shutil.copytree(master, copy_dir)

    return WorkspaceSnapshot(
        master_dir=master,
        copy_dir=copy_dir,
        run_dir=run_dir,
        file_hashes=file_hashes,
    )


def verify_master_unchanged(snapshot: WorkspaceSnapshot) -> tuple[bool, list[str]]:
    """Recompute master directory SHA-256 hashes and return (unchanged, changed_files)."""
    current_hashes = _compute_dir_hashes(snapshot.master_dir)
    all_keys = set(snapshot.file_hashes.keys()) | set(current_hashes.keys())
    changed: list[str] = []

    for key in sorted(all_keys):
        if snapshot.file_hashes.get(key) != current_hashes.get(key):
            changed.append(key)

    return (len(changed) == 0, changed)
