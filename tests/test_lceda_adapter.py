"""Offline lifecycle and safety tests for the headless lceda-pro CLI adapter."""

import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from pinsync.eda_adapter.client import (
    _run_lceda_script,
    apply_actions,
    get_lceda_executable,
    read_board_state,
    run_drc_and_export,
)
from pinsync.schemas import ActionItem


def _make_fake_eprj(base_dir: Path) -> Path:
    proj = base_dir / "demo_board.eprj3"
    proj.mkdir(parents=True, exist_ok=True)
    return proj


def test_lceda_executable_env_override(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("LCEDA_PRO_PATH", r"C:\custom\lceda-pro.exe")
    assert get_lceda_executable() == r"C:\custom\lceda-pro.exe"


def test_lceda_open_invoke_close_lifecycle(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    copy_dir = tmp_path / "runs" / "20261228_164500" / "workspace_copy"
    _make_fake_eprj(copy_dir)

    calls: list[list[str]] = []

    def fake_run(cmd, **kwargs):
        calls.append(cmd)
        subcmd = cmd[1]
        if subcmd == "open":
            assert "--headless" in cmd
            return SimpleNamespace(
                returncode=0,
                stdout=json.dumps({"ok": True, "value": {"sessionId": "sess-123"}}),
                stderr="",
            )
        if subcmd == "invoke":
            assert "--session" in cmd and "sess-123" in cmd
            assert "--code-file" in cmd
            return SimpleNamespace(
                returncode=0,
                stdout=json.dumps(
                    {
                        "ok": True,
                        "value": {
                            "mode": "lceda",
                            "components": {"R3": {"name": "10k"}},
                            "nets": {},
                            "pin_map": {},
                        },
                    }
                ),
                stderr="",
            )
        if subcmd == "session" and cmd[2] == "close":
            assert "--session" in cmd and "sess-123" in cmd
            return SimpleNamespace(returncode=0, stdout='{"ok":true}', stderr="")
        raise AssertionError(f"Unexpected command: {cmd}")

    monkeypatch.setattr("pinsync.eda_adapter.client.subprocess.run", fake_run)

    state = read_board_state(copy_dir, mode="lceda")
    assert state["mode"] == "lceda"
    assert "R3" in state["components"]
    assert [c[1] for c in calls] == ["open", "invoke", "session"]
    assert calls[2][2] == "close"


def test_lceda_session_closed_in_finally_on_invoke_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    copy_dir = tmp_path / "runs" / "20261228_164501" / "workspace_copy"
    _make_fake_eprj(copy_dir)

    calls: list[list[str]] = []

    def fake_run(cmd, **kwargs):
        calls.append(cmd)
        subcmd = cmd[1]
        if subcmd == "open":
            return SimpleNamespace(
                returncode=0,
                stdout=json.dumps({"ok": True, "value": {"sessionId": "sess-err"}}),
                stderr="",
            )
        if subcmd == "invoke":
            return SimpleNamespace(
                returncode=1,
                stdout="",
                stderr="INVOKE_FAILED: simulated error",
            )
        if subcmd == "session" and cmd[2] == "close":
            return SimpleNamespace(returncode=0, stdout='{"ok":true}', stderr="")
        raise AssertionError(f"Unexpected command: {cmd}")

    monkeypatch.setattr("pinsync.eda_adapter.client.subprocess.run", fake_run)

    with pytest.raises(RuntimeError, match="lceda-pro invoke failed"):
        run_drc_and_export(copy_dir, tmp_path / "out", mode="lceda")

    assert [c[1] for c in calls] == ["open", "invoke", "session"]
    assert calls[2][2] == "close"
    assert "sess-err" in calls[2]


def test_lceda_rejects_master_path_and_non_whitelist_action(tmp_path: Path) -> None:
    master_dir = tmp_path / "samples" / "real-board"
    _make_fake_eprj(master_dir)

    item = ActionItem(
        action_type="modify_value",
        target_ref="R3",
        field="value",
        old_value="10k",
        new_value="4.7k",
    )
    with pytest.raises(ValueError, match="outside workspace_copy"):
        apply_actions(master_dir, [item], mode="lceda")

    with pytest.raises(ValueError, match="Unsupported adapter action"):
        _run_lceda_script("eval_arbitrary_js", master_dir)
