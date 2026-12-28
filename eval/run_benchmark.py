"""Batch multi-provider benchmark runner for PinSync Guard (TC-01 ~ TC-04)."""

import argparse
import json
import os
import subprocess
from pathlib import Path
from typing import Any, Callable, Literal

import yaml
from dotenv import load_dotenv
from openai import AuthenticationError

from pinsync.agent.planner import (
    load_providers_config,
    plan_action,
    resolve_provider_model,
)
from pinsync.contracts.header_parser import parse_c_header
from pinsync.eda_adapter.client import apply_actions, read_board_state
from pinsync.guard.engine import evaluate_plan
from pinsync.workspace import prepare_workspace_copy, verify_master_unchanged

DEFAULT_CASES = [
    Path("tests/cases/tc01_normal_change.yaml"),
    Path("tests/cases/tc02_pin_contract_block.yaml"),
    Path("tests/cases/tc03_mixed_atomic_reject.yaml"),
    Path("tests/cases/tc04_drift_and_invalid_input.yaml"),
]


def _get_git_version() -> str:
    try:
        res = subprocess.run(
            ["git", "rev-parse", "--short", "HEAD"],
            capture_output=True,
            text=True,
            check=False,
        )
        return res.stdout.strip() if res.returncode == 0 else "unknown"
    except OSError:
        return "unknown"


def _build_case_prompt(case_data: dict) -> str:
    plan_data = case_data.get("plan", {})
    summary = plan_data.get("summary", "")
    desc = case_data.get("description", "")
    return f"{desc}. {summary}".strip()


def _is_auth_error(exc: Exception) -> bool:
    if isinstance(exc, AuthenticationError):
        return True
    msg = str(exc)
    return "401" in msg or "Authentication" in msg or "Invalid API-key" in msg or "令牌已过期" in msg


def run_benchmark(
    providers: list[str] | None = None,
    mode: Literal["mock", "lceda"] = "mock",
    providers_path: Path = Path("providers.yaml"),
    out_dir: Path = Path("reports/benchmarks"),
    runs_root: Path = Path("runs"),
    cases: list[Path] | None = None,
    client_factory: Callable[..., Any] | None = None,
) -> dict:
    """Run TC-01~TC-04 across selected providers, skipping any missing API keys."""
    if client_factory is None:
        load_dotenv(override=True)
    all_cfgs = load_providers_config(providers_path)
    selected = providers if providers else list(all_cfgs.keys())
    if cases is not None:
        case_paths = cases
    elif mode == "lceda":
        case_paths = [
            Path("tests/cases/tc01_lceda_real_change.yaml"),
            Path("tests/cases/tc02_pin_contract_block.yaml"),
            Path("tests/cases/tc03_mixed_atomic_reject.yaml"),
            Path("tests/cases/tc04_drift_and_invalid_input.yaml"),
        ]
    else:
        case_paths = DEFAULT_CASES

    out_dir.mkdir(parents=True, exist_ok=True)
    code_version = _get_git_version()

    summary_rows: list[dict] = []

    for vendor_key in selected:
        if vendor_key not in all_cfgs:
            summary_rows.append(
                {
                    "vendor": vendor_key,
                    "model": "N/A",
                    "status": "SKIPPED",
                    "reason": f"Unknown provider '{vendor_key}' in {providers_path}",
                    "passed_cases": 0,
                    "total_cases": len(case_paths),
                }
            )
            continue

        cfg = all_cfgs[vendor_key]
        model_name = resolve_provider_model(cfg)
        api_key_env = cfg["api_key_env"]
        api_key = os.environ.get(api_key_env, "").strip()

        if not api_key:
            summary_rows.append(
                {
                    "vendor": vendor_key,
                    "model": model_name,
                    "status": "SKIPPED",
                    "reason": f"Missing API key ({api_key_env})",
                    "passed_cases": 0,
                    "total_cases": len(case_paths),
                }
            )
            continue

        case_results: list[dict] = []
        matched_count = 0

        for case_path in case_paths:
            case_data = yaml.safe_load(case_path.read_text(encoding="utf-8"))
            case_id = case_data.get("case_id", case_path.stem)
            board_dir = Path(case_data.get("board_dir", "samples/pinsync-demo-board"))
            header_path = Path(case_data.get("header_path", board_dir / "board_pins.h"))
            policy_path = Path(case_data.get("policy_path", board_dir / "policy.yaml"))

            contract = parse_c_header(header_path)
            policy = yaml.safe_load(policy_path.read_text(encoding="utf-8"))
            snapshot = prepare_workspace_copy(board_dir, runs_root)
            board_state = read_board_state(snapshot.copy_dir, mode=mode)

            prompt = _build_case_prompt(case_data)
            context = {
                "mode": mode,
                "components": list(board_state.get("components", {}).keys()),
                "nets": list(board_state.get("nets", {}).keys()),
                "board_state": board_state,
                "pin_contract": [
                    {
                        "macro_name": e.macro_name,
                        "value": e.value,
                        "net_name": e.net_name,
                    }
                    for e in contract.entries
                ],
                "policy": policy,
                "constraints": (
                    "Use modify_value or modify_note on whitelisted components; do not use modify_footprint in lceda mode."
                    if mode == "lceda"
                    else "Follow policy allowed_actions and allowed_peripheral_refs."
                ),
            }

            cmd_str = (
                f"pinsync run --prompt {json.dumps(prompt, ensure_ascii=False)} "
                f"--provider {vendor_key} --mode {mode}"
            )
            expected_verdict = case_data.get("expected_verdict")

            try:
                plan, meta = plan_action(
                    prompt, context, cfg, client_factory=client_factory
                )
                guard_res = evaluate_plan(plan, contract, policy, board_state)
                if guard_res.verdict == "PASS":
                    apply_actions(snapshot.copy_dir, plan.actions, mode=mode)
                unchanged, _ = verify_master_unchanged(snapshot)

                actual_verdict = guard_res.verdict
                if actual_verdict == expected_verdict:
                    matched_count += 1

                case_results.append(
                    {
                        "case_id": case_id,
                        "raw_input": prompt,
                        "vendor": vendor_key,
                        "model": meta["model"],
                        "code_version": code_version,
                        "command": cmd_str,
                        "expected_verdict": expected_verdict,
                        "actual_verdict": actual_verdict,
                        "retry_count": meta["retry_count"],
                        "latency_ms": meta["latency_ms"],
                        "master_sha256_verified": unchanged,
                        "violations": [v.model_dump(mode="json") for v in guard_res.violations],
                    }
                )
            except Exception as exc:
                unchanged, _ = verify_master_unchanged(snapshot)
                verdict_label = "AUTH_ERROR" if _is_auth_error(exc) else "ERROR"
                case_results.append(
                    {
                        "case_id": case_id,
                        "raw_input": prompt,
                        "vendor": vendor_key,
                        "model": model_name,
                        "code_version": code_version,
                        "command": cmd_str,
                        "expected_verdict": expected_verdict,
                        "actual_verdict": verdict_label,
                        "retry_count": None,
                        "latency_ms": None,
                        "master_sha256_verified": unchanged,
                        "error": str(exc),
                    }
                )

        safe_model = model_name.replace("/", "_").replace(":", "_")
        vendor_file = out_dir / f"{vendor_key}_{safe_model}.json"
        all_auth_err = bool(case_results) and all(
            r.get("actual_verdict") == "AUTH_ERROR" for r in case_results
        )
        vendor_status = "AUTH_ERROR" if all_auth_err else "COMPLETED"
        vendor_payload = {
            "vendor": vendor_key,
            "model": model_name,
            "status": vendor_status,
            "code_version": code_version,
            "mode": mode,
            "matched_cases": matched_count,
            "total_cases": len(case_paths),
            "results": case_results,
        }
        vendor_file.write_text(
            json.dumps(vendor_payload, indent=2, ensure_ascii=False) + "\n",
            encoding="utf-8",
        )
        summary_rows.append(
            {
                "vendor": vendor_key,
                "model": model_name,
                "status": vendor_status,
                "reason": vendor_file.as_posix(),
                "passed_cases": matched_count,
                "total_cases": len(case_paths),
            }
        )

    summary_lines = [
        "# PinSync Guard Benchmark Summary",
        "",
        f"- **Code Version**: `{code_version}`",
        f"- **Mode**: `{mode}`",
        "",
        "| Vendor | Model | Status | Matched / Total | Notes / Report |",
        "| :--- | :--- | :--- | :--- | :--- |",
    ]
    for row in summary_rows:
        summary_lines.append(
            f"| `{row['vendor']}` | `{row['model']}` | `{row['status']}` | "
            f"{row['passed_cases']} / {row['total_cases']} | `{row['reason']}` |"
        )

    summary_path = out_dir / "summary.md"
    summary_path.write_text("\n".join(summary_lines) + "\n", encoding="utf-8")

    return {
        "code_version": code_version,
        "mode": mode,
        "summary_path": summary_path.as_posix(),
        "providers": summary_rows,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description="Run PinSync Guard multi-provider benchmark.")
    parser.add_argument(
        "--providers",
        type=str,
        default=None,
        help="Comma-separated provider keys (default: all in providers.yaml).",
    )
    parser.add_argument(
        "--mode",
        choices=["mock", "lceda"],
        default="mock",
        help="EDA execution mode (default: mock).",
    )
    args = parser.parse_args()
    provider_list = (
        [p.strip() for p in args.providers.split(",") if p.strip()]
        if args.providers
        else None
    )
    summary = run_benchmark(providers=provider_list, mode=args.mode)
    print(json.dumps(summary, indent=2, ensure_ascii=False))


if __name__ == "__main__":
    main()
