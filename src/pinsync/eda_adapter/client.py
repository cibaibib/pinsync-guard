"""EDA adapter abstraction layer supporting mode='mock' and mode='lceda'."""

import json
import subprocess
from pathlib import Path
from typing import Literal

from pinsync.schemas import ActionItem

_ADAPTER_SCRIPT = Path(__file__).resolve().parent / "scripts" / "pinsync_adapter.mjs"


def _run_lceda_script(action: str, project_dir: Path, payload: dict | None = None) -> dict:
    """Invoke the fixed, pre-validated lceda-pro adapter script via subprocess."""
    if not _ADAPTER_SCRIPT.exists():
        raise FileNotFoundError(f"Adapter script not found: {_ADAPTER_SCRIPT}")

    cmd = [
        "lceda-pro",
        "run",
        str(_ADAPTER_SCRIPT),
        "--action",
        action,
        "--project",
        str(project_dir),
    ]
    if payload is not None:
        cmd.extend(["--payload", json.dumps(payload, ensure_ascii=False)])

    completed = subprocess.run(cmd, capture_output=True, text=True, check=False)
    if completed.returncode != 0:
        raise RuntimeError(
            f"lceda-pro CLI failed (exit={completed.returncode}): {completed.stderr.strip()}"
        )
    return json.loads(completed.stdout)


def read_board_state(
    project_dir: Path, mode: Literal["mock", "lceda"] = "mock"
) -> dict:
    """Read component, net, and pin map state from a project directory."""
    if mode == "mock":
        state_path = Path(project_dir) / "mock_board_state.json"
        if not state_path.exists():
            raise FileNotFoundError(f"Mock board state not found: {state_path}")
        return json.loads(state_path.read_text(encoding="utf-8"))

    if mode == "lceda":
        return _run_lceda_script("read_board_state", Path(project_dir))

    raise ValueError(f"Unsupported EDA mode: {mode}")


def apply_actions(
    copy_dir: Path,
    actions: list[ActionItem],
    mode: Literal["mock", "lceda"] = "mock",
) -> dict:
    """Apply validated ActionItems ONLY inside the isolated workspace_copy directory."""
    if mode == "mock":
        state_path = Path(copy_dir) / "mock_board_state.json"
        if not state_path.exists():
            raise FileNotFoundError(f"Mock board state not found in copy: {state_path}")

        state = json.loads(state_path.read_text(encoding="utf-8"))
        components = state.setdefault("components", {})
        changes: list[dict] = []

        for item in actions:
            comp = components.get(item.target_ref)
            if comp is None:
                raise KeyError(f"Component '{item.target_ref}' not found in board state")
            before_val = comp.get(item.field)
            comp[item.field] = item.new_value
            changes.append(
                {
                    "action_type": item.action_type,
                    "target_ref": item.target_ref,
                    "field": item.field,
                    "before": before_val,
                    "after": item.new_value,
                }
            )

        state_path.write_text(
            json.dumps(state, indent=2, ensure_ascii=False) + "\n",
            encoding="utf-8",
        )
        return {"mode": "mock", "applied_count": len(changes), "changes": changes}

    if mode == "lceda":
        return _run_lceda_script(
            "apply_actions",
            Path(copy_dir),
            payload={"actions": [a.model_dump(mode="json") for a in actions]},
        )

    raise ValueError(f"Unsupported EDA mode: {mode}")


def run_drc_and_export(
    copy_dir: Path,
    out_dir: Path,
    mode: Literal["mock", "lceda"] = "mock",
) -> dict:
    """Run DRC verification and optional manufacture export on the workspace copy."""
    if mode == "mock":
        return {
            "mode": "mock",
            "drc_passed": True,
            "warnings": [],
            "exports": [],
        }

    if mode == "lceda":
        return _run_lceda_script(
            "run_drc_and_export",
            Path(copy_dir),
            payload={"out_dir": str(out_dir)},
        )

    raise ValueError(f"Unsupported EDA mode: {mode}")
