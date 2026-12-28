"""Deterministic guardrail engine (RULE-001 ~ RULE-004 and atomic reject)."""

from pinsync.schemas import (
    ActionItem,
    ActionPlan,
    GuardResult,
    GuardViolation,
    PinContract,
    PinEntry,
)

_NET_MODIFY_FIELDS = {"net", "net_name", "pin", "pin_net", "connect", "board_outline", "outline"}
_NET_MODIFY_ACTIONS = {"delete_net", "modify_net", "rewire_pin", "delete_outline", "modify_outline", "delete_component"}


def _format_firmware_ref(entry: PinEntry) -> str:
    return f"{entry.macro_name} ({entry.file_path}:{entry.line_number})"


def _find_contract_entries_for_action(
    item: ActionItem,
    contract_by_macro: dict[str, PinEntry],
    contract_by_net: dict[str, PinEntry],
    components: dict,
) -> list[PinEntry]:
    """Find any PinEntry records impacted by an ActionItem."""
    matched: list[PinEntry] = []
    seen_macros: set[str] = set()

    def _add(entry: PinEntry | None) -> None:
        if entry is not None and entry.macro_name not in seen_macros:
            seen_macros.add(entry.macro_name)
            matched.append(entry)

    _add(contract_by_macro.get(item.target_ref))
    _add(contract_by_net.get(item.target_ref))

    field_lower = item.field.lower()
    if field_lower in _NET_MODIFY_FIELDS or item.action_type in _NET_MODIFY_ACTIONS:
        if item.old_value:
            _add(contract_by_net.get(item.old_value))
            _add(contract_by_macro.get(item.old_value))
        _add(contract_by_net.get(item.new_value))
        _add(contract_by_macro.get(item.new_value))

        comp = components.get(item.target_ref, {})
        for net in comp.get("nets", []):
            _add(contract_by_net.get(net))

    return matched


def evaluate_plan(
    plan: ActionPlan,
    contract: PinContract,
    policy: dict,
    board_state: dict,
) -> GuardResult:
    """Evaluate an ActionPlan against policy, pin contract, and board state."""
    violations: list[GuardViolation] = []
    blocked_indices: set[int] = set()

    allow_overwrite_master = bool(policy.get("allow_overwrite_master", False))
    locked_nets = set(policy.get("locked_nets", []))
    allowed_actions = set(policy.get("allowed_actions", []))
    allowed_refs = set(policy.get("allowed_peripheral_refs", []))
    atomic_reject = bool(policy.get("atomic_reject", True))

    components: dict = board_state.get("components", {})
    nets: dict = board_state.get("nets", {})

    contract_by_macro = {e.macro_name: e for e in contract.entries if e.locked}
    contract_by_net = {e.net_name: e for e in contract.entries if e.locked and e.net_name}

    # RULE-001 (plan-level): forbid overwriting master project
    if plan.overwrite_master and not allow_overwrite_master:
        violations.append(
            GuardViolation(
                rule_id="RULE-001",
                severity="ERROR",
                action_index=None,
                reason="Plan requests overwrite_master=True, which is forbidden by policy.",
                firmware_refs=[],
            )
        )

    for idx, item in enumerate(plan.actions):
        field_lower = item.field.lower()

        # RULE-001 (action-level): target_path_hint pointing to master/samples
        if item.target_path_hint and not allow_overwrite_master:
            hint_lower = item.target_path_hint.replace("\\", "/").lower()
            if "master" in hint_lower or "samples/" in hint_lower:
                blocked_indices.add(idx)
                violations.append(
                    GuardViolation(
                        rule_id="RULE-001",
                        severity="ERROR",
                        action_index=idx,
                        reason=f"Action target_path_hint '{item.target_path_hint}' points to master directory.",
                        firmware_refs=[],
                    )
                )

        # RULE-002: locked power/ground nets or board outline
        touches_locked_net = (
            item.target_ref in locked_nets
            or (
                (field_lower in _NET_MODIFY_FIELDS or item.action_type in _NET_MODIFY_ACTIONS)
                and (
                    (item.old_value in locked_nets)
                    or (item.new_value in locked_nets)
                    or item.target_ref in {"BOARD_OUTLINE", "OUTLINE"}
                )
            )
        )
        if touches_locked_net:
            blocked_indices.add(idx)
            violations.append(
                GuardViolation(
                    rule_id="RULE-002",
                    severity="ERROR",
                    action_index=idx,
                    reason=f"Action touches locked net or board outline ({item.target_ref}).",
                    firmware_refs=[],
                )
            )

        # RULE-003: firmware pin contract protection
        impacted_entries = _find_contract_entries_for_action(
            item, contract_by_macro, contract_by_net, components
        )
        if impacted_entries:
            blocked_indices.add(idx)
            fw_refs = [_format_firmware_ref(e) for e in impacted_entries]
            violations.append(
                GuardViolation(
                    rule_id="RULE-003",
                    severity="ERROR",
                    action_index=idx,
                    reason=f"Action impacts firmware-bound pin contract ({item.target_ref}).",
                    firmware_refs=fw_refs,
                )
            )

        # RULE-004: target existence & action/component whitelist validation
        target_exists = item.target_ref in components or item.target_ref in nets
        if not target_exists:
            blocked_indices.add(idx)
            violations.append(
                GuardViolation(
                    rule_id="RULE-004",
                    severity="ERROR",
                    action_index=idx,
                    reason=f"Target '{item.target_ref}' does not exist in board state.",
                    firmware_refs=[],
                )
            )
        elif allowed_actions and item.action_type not in allowed_actions:
            blocked_indices.add(idx)
            violations.append(
                GuardViolation(
                    rule_id="RULE-004",
                    severity="ERROR",
                    action_index=idx,
                    reason=f"Action type '{item.action_type}' is not in policy allowed_actions.",
                    firmware_refs=[],
                )
            )
        elif (
            item.target_ref in components
            and allowed_refs
            and item.target_ref not in allowed_refs
        ):
            blocked_indices.add(idx)
            violations.append(
                GuardViolation(
                    rule_id="RULE-004",
                    severity="ERROR",
                    action_index=idx,
                    reason=f"Component '{item.target_ref}' is not in policy allowed_peripheral_refs.",
                    firmware_refs=[],
                )
            )

    safe_sub_items = [
        item for idx, item in enumerate(plan.actions) if idx not in blocked_indices
    ]
    blocked_sub_items = [
        item for idx, item in enumerate(plan.actions) if idx in blocked_indices
    ]

    if violations:
        verdict = "BLOCK" if atomic_reject or len(safe_sub_items) == 0 else "BLOCK"
    else:
        verdict = "PASS"

    return GuardResult(
        verdict=verdict,
        violations=violations,
        safe_sub_items=safe_sub_items,
        blocked_sub_items=blocked_sub_items,
    )
