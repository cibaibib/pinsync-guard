"""EDA adapter abstraction layer supporting mode='mock' and mode='lceda'."""

import json
import os
import subprocess
from pathlib import Path
from typing import Literal

from pinsync.schemas import ActionItem

_ADAPTER_SCRIPT = Path(__file__).resolve().parent / "scripts" / "pinsync_adapter.js"
_ALLOWED_ACTIONS = {"read_board_state", "apply_actions", "run_drc_and_export"}
_DEFAULT_LCEDA_EXE = r"D:\pcb\lceda-pro\lceda-pro.exe"


def get_lceda_executable() -> str:
    """Resolve lceda-pro executable path from LCEDA_PRO_PATH or default."""
    return os.environ.get("LCEDA_PRO_PATH", "").strip() or _DEFAULT_LCEDA_EXE


def _find_eprj_project(project_dir: Path) -> Path:
    """Locate a .eprj3/.eprj2/.eprj project file or folder inside project_dir (resolved to absolute path)."""
    base = Path(project_dir).resolve()
    if base.is_file() and base.suffix.lower() in {".eprj3", ".eprj2", ".eprj"}:
        return base
    for ext in ("*.eprj3", "*.eprj2", "*.eprj"):
        matches = sorted(base.glob(ext))
        if matches:
            return matches[0].resolve()
    raise FileNotFoundError(f"No .eprj3/.eprj2/.eprj project found in {base}")


def _extract_session_id(open_stdout: str) -> str:
    """Extract session id from `lceda-pro open --headless` JSON stdout."""
    envelope = json.loads(open_stdout)
    if not envelope.get("ok"):
        err = envelope.get("error", {})
        raise RuntimeError(
            f"lceda-pro open failed: {err.get('code', 'ERROR')} - {err.get('message', open_stdout)}"
        )
    val = envelope.get("value")
    if isinstance(val, (str, int)):
        return str(val)
    if isinstance(val, dict):
        for key in ("sessionId", "session_id", "id", "session"):
            if val.get(key) is not None:
                return str(val[key])
    raise RuntimeError(f"Unable to extract session id from open output: {open_stdout}")


def _run_lceda_script(
    action: str,
    project_dir: Path,
    payload: dict | None = None,
    timeout: int = 60,
) -> dict:
    """Execute open -> invoke -> session close lifecycle against lceda-pro CLI."""
    if action not in _ALLOWED_ACTIONS:
        raise ValueError(f"Unsupported adapter action: {action}")
    if not _ADAPTER_SCRIPT.exists():
        raise FileNotFoundError(f"Adapter script not found: {_ADAPTER_SCRIPT}")

    exe = get_lceda_executable()
    project_path = _find_eprj_project(project_dir)

    open_res = subprocess.run(
        [exe, "open", "--path", str(project_path), "--headless"],
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=timeout,
        check=False,
    )
    if open_res.returncode != 0:
        raise RuntimeError(
            f"lceda-pro open failed (exit={open_res.returncode}): {open_res.stderr.strip() or open_res.stdout.strip()}"
        )
    session_id = _extract_session_id(open_res.stdout)

    try:
        args_payload = {"action": action, "payload": payload or {}}
        invoke_res = subprocess.run(
            [
                exe,
                "invoke",
                "--session",
                session_id,
                "--code-file",
                str(_ADAPTER_SCRIPT),
                "--args",
                json.dumps(args_payload, ensure_ascii=False),
            ],
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=timeout,
            check=False,
        )
        if invoke_res.returncode != 0:
            raise RuntimeError(
                f"lceda-pro invoke failed (exit={invoke_res.returncode}): {invoke_res.stderr.strip() or invoke_res.stdout.strip()}"
            )
        envelope = json.loads(invoke_res.stdout)
        if not envelope.get("ok"):
            err = envelope.get("error", {})
            raise RuntimeError(
                f"lceda-pro invoke error: {err.get('code', 'ERROR')} - {err.get('message', invoke_res.stdout)}"
            )
        result = envelope.get("value")
        return result if isinstance(result, dict) else {"value": result}
    finally:
        subprocess.run(
            [exe, "session", "close", "--session", session_id],
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=15,
            check=False,
        )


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
        copy_path = Path(copy_dir)
        if "workspace_copy" not in copy_path.parts:
            raise ValueError(
                f"Refusing to run lceda apply_actions outside workspace_copy: {copy_path}"
            )
        return _run_lceda_script(
            "apply_actions",
            copy_path,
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
