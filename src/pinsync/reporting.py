"""Report generation (hardware_diff.md, firmware_impact.md, result.json) and drift detection."""

from pathlib import Path

from pinsync.schemas import PinContract, RunReport


def detect_drift(contract: PinContract, board_state: dict) -> list[dict]:
    """Compare firmware C header pin contract against actual board pin/net mapping."""
    pin_map: dict = board_state.get("pin_map", {})
    nets: dict = board_state.get("nets", {})
    drifts: list[dict] = []

    for entry in contract.entries:
        if pin_map:
            actual_net = pin_map.get(entry.value)
            if actual_net is None:
                drifts.append(
                    {
                        "macro_name": entry.macro_name,
                        "pin_value": entry.value,
                        "expected_net": entry.net_name,
                        "actual_net": None,
                        "file_path": entry.file_path,
                        "line_number": entry.line_number,
                        "status": "MISSING_PIN",
                    }
                )
            elif entry.net_name and actual_net != entry.net_name:
                drifts.append(
                    {
                        "macro_name": entry.macro_name,
                        "pin_value": entry.value,
                        "expected_net": entry.net_name,
                        "actual_net": actual_net,
                        "file_path": entry.file_path,
                        "line_number": entry.line_number,
                        "status": "NET_MISMATCH",
                    }
                )
        elif entry.net_name and entry.net_name not in nets:
            drifts.append(
                {
                    "macro_name": entry.macro_name,
                    "pin_value": entry.value,
                    "expected_net": entry.net_name,
                    "actual_net": None,
                    "file_path": entry.file_path,
                    "line_number": entry.line_number,
                    "status": "MISSING_NET",
                }
            )

    return drifts


def write_reports(
    report: RunReport,
    out_dir: Path,
    changes: list[dict] | None = None,
) -> tuple[Path, Path]:
    """Write hardware_diff.md, firmware_impact.md, and result.json into out_dir."""
    target_dir = Path(out_dir)
    target_dir.mkdir(parents=True, exist_ok=True)

    hw_diff_path = target_dir / "hardware_diff.md"
    fw_impact_path = target_dir / "firmware_impact.md"
    result_json_path = target_dir / "result.json"

    # Build hardware_diff.md
    hw_lines = [
        "# Hardware Diff Report",
        "",
        f"- **Run ID**: `{report.run_id}`",
        f"- **Mode**: `{report.mode}`",
        f"- **Verdict**: `{report.verdict}`",
        f"- **Master SHA-256 Verified (Unchanged)**: `{report.master_sha256_verified}`",
        "",
    ]
    if report.verdict == "PASS" and changes:
        hw_lines.extend(
            [
                "| Target | Field | Before | After |",
                "| :--- | :--- | :--- | :--- |",
            ]
        )
        for ch in changes:
            hw_lines.append(
                f"| `{ch['target_ref']}` | `{ch['field']}` | `{ch.get('before')}` | `{ch['after']}` |"
            )
    else:
        hw_lines.append("No hardware changes applied to workspace copy.")
    hw_diff_path.write_text("\n".join(hw_lines) + "\n", encoding="utf-8")

    # Build firmware_impact.md
    fw_lines = [
        "# Firmware Impact Report",
        "",
        f"- **Run ID**: `{report.run_id}`",
        f"- **Mode**: `{report.mode}`",
        f"- **Verdict**: `{report.verdict}`",
        "",
    ]
    if report.verdict == "PASS":
        fw_lines.append("Zero firmware impact: no contracted pin or locked net was modified.")
    else:
        fw_lines.append("## Violations")
        fw_lines.append("")
        for v in report.violations:
            refs = ", ".join(v.firmware_refs) if v.firmware_refs else "N/A"
            fw_lines.append(
                f"- **[{v.rule_id}]** ({v.severity}) {v.reason} | Firmware Refs: `{refs}`"
            )
        if report.guard_result and report.guard_result.safe_sub_items:
            fw_lines.extend(["", "## Safe Split Suggestions", ""])
            for safe_item in report.guard_result.safe_sub_items:
                fw_lines.append(
                    f"- `{safe_item.action_type}` on `{safe_item.target_ref}` (`{safe_item.field}` -> `{safe_item.new_value}`)"
                )
    fw_impact_path.write_text("\n".join(fw_lines) + "\n", encoding="utf-8")

    report.artifacts["hardware_diff"] = hw_diff_path.as_posix()
    report.artifacts["firmware_impact"] = fw_impact_path.as_posix()
    report.artifacts["result_json"] = result_json_path.as_posix()

    result_json_path.write_text(report.model_dump_json(indent=2) + "\n", encoding="utf-8")
    return hw_diff_path, fw_impact_path
