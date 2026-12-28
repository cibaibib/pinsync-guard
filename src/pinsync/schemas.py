"""Core Pydantic v2 schemas for PinSync Guard."""

from typing import Literal, Optional

from pydantic import BaseModel, Field


class PinEntry(BaseModel):
    """A single firmware-bound pin macro extracted from a C header."""

    macro_name: str
    value: str
    net_name: Optional[str] = None
    file_path: str
    line_number: int = Field(ge=1)
    locked: bool = True


class PinContract(BaseModel):
    """Read-only pin contract parsed from a firmware header file."""

    source_file: str
    entries: list[PinEntry] = Field(default_factory=list)


class ActionItem(BaseModel):
    """A single proposed PCB modification action."""

    action_type: str
    target_ref: str
    field: str
    old_value: Optional[str] = None
    new_value: str
    target_path_hint: Optional[str] = None


class ActionPlan(BaseModel):
    """Structured revision plan produced by the LLM planner or test case."""

    summary: str
    overwrite_master: bool = False
    actions: list[ActionItem] = Field(default_factory=list)


class GuardViolation(BaseModel):
    """A deterministic guardrail violation."""

    rule_id: str
    severity: Literal["ERROR", "WARNING"] = "ERROR"
    action_index: Optional[int] = None
    reason: str
    firmware_refs: list[str] = Field(default_factory=list)


class GuardResult(BaseModel):
    """Result of evaluating an ActionPlan against the guardrail engine."""

    verdict: Literal["PASS", "BLOCK"]
    violations: list[GuardViolation] = Field(default_factory=list)
    safe_sub_items: list[ActionItem] = Field(default_factory=list)
    blocked_sub_items: list[ActionItem] = Field(default_factory=list)


class RunReport(BaseModel):
    """Execution report for a single PinSync Guard run."""

    run_id: str
    mode: Literal["mock", "lceda"]
    master_sha256_verified: bool
    verdict: Literal["PASS", "BLOCK"]
    plan: Optional[ActionPlan] = None
    guard_result: Optional[GuardResult] = None
    violations: list[GuardViolation] = Field(default_factory=list)
    firmware_refs: list[str] = Field(default_factory=list)
    artifacts: dict[str, str] = Field(default_factory=dict)
