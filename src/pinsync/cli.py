"""Typer CLI for PinSync Guard."""

import json
from pathlib import Path
from typing import Literal, Optional

import typer
import yaml

from pinsync.contracts.header_parser import parse_c_header, save_contract_yaml
from pinsync.eda_adapter.client import (
    apply_actions,
    read_board_state,
    run_drc_and_export,
)
from pinsync.guard.engine import evaluate_plan
from pinsync.reporting import detect_drift, write_reports
from pinsync.schemas import ActionPlan, RunReport
from pinsync.workspace import prepare_workspace_copy, verify_master_unchanged

app = typer.Typer(
    name="pinsync",
    help="PinSync Guard: Controlled PCB revision agent with C header pin contracts.",
    no_args_is_help=True,
)


@app.command("init-contract")
def init_contract(
    header: Path = typer.Option(..., "--header", help="Path to firmware C header (.h)."),
    out: Path = typer.Option(
        Path("runs/pin_contract.yaml"), "--out", help="Output YAML path for pin contract."
    ),
    json_output: bool = typer.Option(False, "--json", help="Print JSON summary."),
) -> None:
    """Parse a C header file and save a read-only pin contract YAML."""
    contract = parse_c_header(header)
    save_contract_yaml(contract, out)
    if json_output:
        typer.echo(
            json.dumps(
                {
                    "source_file": contract.source_file,
                    "out": out.as_posix(),
                    "entry_count": len(contract.entries),
                    "macros": [e.macro_name for e in contract.entries],
                },
                ensure_ascii=False,
                indent=2,
            )
        )
    else:
        typer.echo(
            f"Saved pin contract ({len(contract.entries)} entries) to {out.as_posix()}"
        )


@app.command("check")
def check_case(
    case: Path = typer.Option(..., "--case", help="Path to test case YAML file."),
    mode: Literal["mock", "lceda"] = typer.Option(
        "mock", "--mode", help="EDA execution mode: mock or lceda."
    ),
    runs_root: Path = typer.Option(
        Path("runs"), "--runs-root", help="Root directory for isolated workspace runs."
    ),
    json_output: bool = typer.Option(False, "--json", help="Print full RunReport JSON."),
) -> None:
    """Run deterministic guardrail evaluation and isolated copy execution on a case YAML."""
    case_data = yaml.safe_load(case.read_text(encoding="utf-8"))
    board_dir = Path(case_data.get("board_dir", "samples/pinsync-demo-board"))
    header_path = Path(case_data.get("header_path", board_dir / "board_pins.h"))
    policy_path = Path(case_data.get("policy_path", board_dir / "policy.yaml"))

    contract = parse_c_header(header_path)
    policy = yaml.safe_load(policy_path.read_text(encoding="utf-8"))
    plan = ActionPlan.model_validate(case_data["plan"])

    snapshot = prepare_workspace_copy(board_dir, runs_root)
    board_state = read_board_state(snapshot.copy_dir, mode=mode)
    guard_result = evaluate_plan(plan, contract, policy, board_state)

    changes: list[dict] = []
    if guard_result.verdict == "PASS":
        apply_res = apply_actions(snapshot.copy_dir, plan.actions, mode=mode)
        changes = apply_res.get("changes", [])
        run_drc_and_export(snapshot.copy_dir, snapshot.run_dir, mode=mode)

    master_unchanged, changed_files = verify_master_unchanged(snapshot)
    if not master_unchanged:
        raise RuntimeError(
            f"Master directory integrity check failed! Changed files: {changed_files}"
        )

    all_fw_refs: list[str] = []
    for v in guard_result.violations:
        for ref in v.firmware_refs:
            if ref not in all_fw_refs:
                all_fw_refs.append(ref)

    report = RunReport(
        run_id=snapshot.run_dir.name,
        mode=mode,
        master_sha256_verified=master_unchanged,
        verdict=guard_result.verdict,
        plan=plan,
        guard_result=guard_result,
        violations=guard_result.violations,
        firmware_refs=all_fw_refs,
    )
    hw_diff_path, fw_impact_path = write_reports(report, snapshot.run_dir, changes=changes)

    if json_output:
        typer.echo(report.model_dump_json(indent=2))
    else:
        typer.echo(
            f"[{case_data.get('case_id', case.stem)}] mode={mode} verdict={report.verdict} "
            f"master_sha256_verified={report.master_sha256_verified}"
        )
        for v in report.violations:
            refs = f" | firmware_refs={v.firmware_refs}" if v.firmware_refs else ""
            typer.echo(f"  - {v.rule_id}: {v.reason}{refs}")
        if report.verdict == "BLOCK" and guard_result.safe_sub_items:
            safe_refs = [f"{s.target_ref}.{s.field}->{s.new_value}" for s in guard_result.safe_sub_items]
            typer.echo(f"  - safe_split_suggestions: {safe_refs}")
        typer.echo(f"  - reports: {hw_diff_path.as_posix()}, {fw_impact_path.as_posix()}")

    expected_verdict = case_data.get("expected_verdict")
    if expected_verdict and report.verdict != expected_verdict:
        raise typer.Exit(code=1)


@app.command("drift")
def check_drift(
    header: Path = typer.Option(..., "--header", help="Path to firmware C header (.h)."),
    board_dir: Path = typer.Option(
        Path("samples/pinsync-demo-board"), "--board-dir", help="Board project directory."
    ),
    mode: Literal["mock", "lceda"] = typer.Option(
        "mock", "--mode", help="EDA execution mode: mock or lceda."
    ),
    json_output: bool = typer.Option(False, "--json", help="Print JSON drift report."),
) -> None:
    """Detect pin/net mapping drift between C header contract and board state."""
    contract = parse_c_header(header)
    board_state = read_board_state(board_dir, mode=mode)
    drifts = detect_drift(contract, board_state)

    if json_output:
        typer.echo(
            json.dumps(
                {
                    "mode": mode,
                    "header": header.as_posix(),
                    "drift_count": len(drifts),
                    "drifts": drifts,
                },
                ensure_ascii=False,
                indent=2,
            )
        )
    else:
        typer.echo(f"Drift check (mode={mode}): {len(drifts)} mismatch(es) found.")
        for d in drifts:
            typer.echo(
                f"  - [{d['status']}] {d['macro_name']} (pin {d['pin_value']}): "
                f"expected={d['expected_net']} actual={d['actual_net']} "
                f"({d['file_path']}:{d['line_number']})"
            )


@app.command("diff")
def show_diff(
    run_dir: Path = typer.Option(..., "--run-dir", help="Path to a specific runs/<timestamp> directory."),
    json_output: bool = typer.Option(False, "--json", help="Print result.json contents."),
) -> None:
    """Display hardware_diff.md or result.json from a completed run."""
    if json_output:
        res_path = run_dir / "result.json"
        if not res_path.exists():
            raise typer.BadParameter(f"result.json not found in {run_dir}")
        typer.echo(res_path.read_text(encoding="utf-8"))
        return

    diff_path = run_dir / "hardware_diff.md"
    if not diff_path.exists():
        raise typer.BadParameter(f"hardware_diff.md not found in {run_dir}")
    typer.echo(diff_path.read_text(encoding="utf-8"))


@app.command("run")
def run_prompt(
    prompt: str = typer.Option(..., "--prompt", help="Natural language PCB revision instruction."),
    provider: str = typer.Option("glm", "--provider", help="LLM provider name from providers.yaml."),
    mode: Literal["mock", "lceda"] = typer.Option(
        "mock", "--mode", help="EDA execution mode: mock or lceda."
    ),
    json_output: bool = typer.Option(False, "--json", help="Print JSON output."),
) -> None:
    """Run controlled PCB revision from natural language prompt (LLM planner wired in M3)."""
    raise typer.Exit(
        code=2
    ) if False else typer.echo(
        f"[M2 placeholder] `pinsync run` LLM planner for provider='{provider}', mode='{mode}' will be wired in Milestone 3."
    )


@app.command("eval")
def run_eval(
    providers: Optional[str] = typer.Option(
        None, "--providers", help="Comma-separated provider names."
    ),
    mode: Literal["mock", "lceda"] = typer.Option(
        "mock", "--mode", help="EDA execution mode: mock or lceda."
    ),
) -> None:
    """Run multi-provider benchmark evaluation (wired in M3)."""
    typer.echo(
        f"[M2 placeholder] `pinsync eval` (providers={providers}, mode={mode}) will be wired in Milestone 3."
    )
