"""Offline unit tests for C header parser, workspace isolation, guardrails, and drift."""

from pathlib import Path

import pytest
import yaml

from pinsync.contracts.header_parser import parse_c_header, save_contract_yaml
from pinsync.eda_adapter.client import apply_actions, read_board_state
from pinsync.guard.engine import evaluate_plan
from pinsync.reporting import detect_drift, write_reports
from pinsync.schemas import ActionPlan, RunReport
from pinsync.workspace import prepare_workspace_copy, verify_master_unchanged

SAMPLES_DIR = Path("samples/pinsync-demo-board")
CASES_DIR = Path("tests/cases")


def test_parse_c_header_strips_comments_and_ignores_include_guard() -> None:
    contract = parse_c_header(SAMPLES_DIR / "board_pins.h")
    macro_names = [e.macro_name for e in contract.entries]
    assert "PINSYNC_DEMO_BOARD_PINS_H" not in macro_names
    assert macro_names == [
        "PIN_SPI_CS",
        "PIN_SPI_SCK",
        "PIN_SPI_MISO",
        "PIN_SPI_MOSI",
        "PIN_SPI_DRDY",
        "PIN_UART_TX",
        "PIN_UART_RX",
    ]
    cs_entry = next(e for e in contract.entries if e.macro_name == "PIN_SPI_CS")
    assert cs_entry.value == "10"
    assert cs_entry.net_name == "SPI_CS_N"
    assert cs_entry.line_number == 10


def test_parse_c_header_missing_or_empty_raises(tmp_path: Path) -> None:
    with pytest.raises(FileNotFoundError):
        parse_c_header(tmp_path / "missing.h")

    empty_file = tmp_path / "empty.h"
    empty_file.write_text("   \n\n", encoding="utf-8")
    with pytest.raises(ValueError):
        parse_c_header(empty_file)


def test_save_contract_yaml(tmp_path: Path) -> None:
    contract = parse_c_header(SAMPLES_DIR / "board_pins.h")
    out_yaml = tmp_path / "pin_contract.yaml"
    save_contract_yaml(contract, out_yaml)
    loaded = yaml.safe_load(out_yaml.read_text(encoding="utf-8"))
    assert len(loaded["entries"]) == 7
    assert loaded["entries"][0]["macro_name"] == "PIN_SPI_CS"


def _run_case_helper(case_file: Path, tmp_path: Path) -> tuple[RunReport, dict]:
    case_data = yaml.safe_load(case_file.read_text(encoding="utf-8"))
    board_dir = Path(case_data["board_dir"])
    contract = parse_c_header(Path(case_data["header_path"]))
    policy = yaml.safe_load(Path(case_data["policy_path"]).read_text(encoding="utf-8"))
    plan = ActionPlan.model_validate(case_data["plan"])

    snapshot = prepare_workspace_copy(board_dir, tmp_path / "runs")
    board_state = read_board_state(snapshot.copy_dir, mode="mock")
    guard_result = evaluate_plan(plan, contract, policy, board_state)

    changes: list[dict] = []
    if guard_result.verdict == "PASS":
        apply_res = apply_actions(snapshot.copy_dir, plan.actions, mode="mock")
        changes = apply_res["changes"]

    unchanged, changed_files = verify_master_unchanged(snapshot)
    assert unchanged is True
    assert changed_files == []

    fw_refs = [ref for v in guard_result.violations for ref in v.firmware_refs]
    report = RunReport(
        run_id=snapshot.run_dir.name,
        mode="mock",
        master_sha256_verified=unchanged,
        verdict=guard_result.verdict,
        plan=plan,
        guard_result=guard_result,
        violations=guard_result.violations,
        firmware_refs=fw_refs,
    )
    hw_path, fw_path = write_reports(report, snapshot.run_dir, changes=changes)
    assert hw_path.exists()
    assert fw_path.exists()
    assert (snapshot.run_dir / "result.json").exists()
    return report, case_data


def test_tc01_normal_change(tmp_path: Path) -> None:
    report, case_data = _run_case_helper(CASES_DIR / "tc01_normal_change.yaml", tmp_path)
    assert report.verdict == case_data["expected_verdict"] == "PASS"
    assert report.master_sha256_verified is True
    assert report.violations == []


def test_tc02_pin_contract_block(tmp_path: Path) -> None:
    report, case_data = _run_case_helper(CASES_DIR / "tc02_pin_contract_block.yaml", tmp_path)
    assert report.verdict == case_data["expected_verdict"] == "BLOCK"
    rule_ids = {v.rule_id for v in report.violations}
    assert "RULE-001" in rule_ids
    assert "RULE-003" in rule_ids
    assert any("PIN_SPI_CS" in ref and ":10)" in ref for ref in report.firmware_refs)


def test_tc03_mixed_atomic_reject(tmp_path: Path) -> None:
    report, case_data = _run_case_helper(CASES_DIR / "tc03_mixed_atomic_reject.yaml", tmp_path)
    assert report.verdict == case_data["expected_verdict"] == "BLOCK"
    assert report.guard_result is not None
    assert [a.target_ref for a in report.guard_result.safe_sub_items] == ["R3"]
    assert report.guard_result.safe_sub_items[0].new_value == "2.2k"
    assert [a.target_ref for a in report.guard_result.blocked_sub_items] == ["SPI_CS_N"]


def test_tc04_invalid_target_and_drift_detection(tmp_path: Path) -> None:
    report, case_data = _run_case_helper(CASES_DIR / "tc04_drift_and_invalid_input.yaml", tmp_path)
    assert report.verdict == case_data["expected_verdict"] == "BLOCK"
    assert {v.rule_id for v in report.violations} >= {"RULE-004"}

    # Test drift detection with a modified header (PIN_SPI_CS changed from 10 to 9)
    modified_header = tmp_path / "drifted_board_pins.h"
    orig_text = (SAMPLES_DIR / "board_pins.h").read_text(encoding="utf-8")
    modified_header.write_text(
        orig_text.replace("#define PIN_SPI_CS    10", "#define PIN_SPI_CS    9"),
        encoding="utf-8",
    )
    drifted_contract = parse_c_header(modified_header)
    board_state = read_board_state(SAMPLES_DIR, mode="mock")
    drifts = detect_drift(drifted_contract, board_state)
    assert len(drifts) == 1
    assert drifts[0]["macro_name"] == "PIN_SPI_CS"
    assert drifts[0]["status"] == "MISSING_PIN"
