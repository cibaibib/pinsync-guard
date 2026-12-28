"""Unit tests for multi-provider LLM planner and benchmark runner (offline stubs)."""

import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from eval.run_benchmark import run_benchmark
from pinsync.agent.planner import load_providers_config, plan_action


def _make_stub_client(responses: list[str], captured_kwargs: list[dict] | None = None):
    """Build a minimal OpenAI-compatible stub client returning queued responses."""
    queue = list(responses)

    class _Completions:
        def create(self, **kwargs):
            if captured_kwargs is not None:
                captured_kwargs.append(kwargs)
            content = queue.pop(0)
            return SimpleNamespace(
                choices=[SimpleNamespace(message=SimpleNamespace(content=content))]
            )

    class _Chat:
        def __init__(self):
            self.completions = _Completions()

    class _Client:
        def __init__(self, **kwargs):
            self.chat = _Chat()

    return lambda **kwargs: _Client(**kwargs)


def test_providers_yaml_constraints() -> None:
    cfgs = load_providers_config(Path("providers.yaml"))
    assert set(cfgs.keys()) == {"deepseek", "kimi", "gemini", "glm", "qwen", "doubao"}
    assert cfgs["kimi"]["model"] == "kimi-k3.1-pro"
    assert cfgs["gemini"]["allow_reasoning_effort"] is False
    assert cfgs["glm"]["model"] == "glm-4.7-flash"
    assert "Doubao" in cfgs["doubao"]["model"]


def test_plan_action_valid_json_no_retry(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("ZHIPU_API_KEY", "stub-key")
    cfgs = load_providers_config(Path("providers.yaml"))
    valid_json = json.dumps(
        {
            "summary": "Change R3 footprint to 0805",
            "overwrite_master": False,
            "actions": [
                {
                    "action_type": "modify_footprint",
                    "target_ref": "R3",
                    "field": "footprint",
                    "old_value": "0603",
                    "new_value": "0805",
                }
            ],
        }
    )
    stub = _make_stub_client([valid_json])
    plan, meta = plan_action(
        "Change R3 footprint", {"components": ["R3"]}, cfgs["glm"], client_factory=stub
    )
    assert plan.overwrite_master is False
    assert plan.actions[0].target_ref == "R3"
    assert meta["retry_count"] == 0
    assert meta["model"] == "glm-4.7-flash"
    assert len(meta["raw_outputs"]) == 1


def test_plan_action_retries_once_on_invalid_json(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("ZHIPU_API_KEY", "stub-key")
    cfgs = load_providers_config(Path("providers.yaml"))
    valid_json = json.dumps(
        {
            "summary": "Change R3 footprint to 0805",
            "overwrite_master": False,
            "actions": [],
        }
    )
    stub = _make_stub_client(["NOT_VALID_JSON", f"```json\n{valid_json}\n```"])
    plan, meta = plan_action(
        "Change R3 footprint", {"components": ["R3"]}, cfgs["glm"], client_factory=stub
    )
    assert plan.summary == "Change R3 footprint to 0805"
    assert meta["retry_count"] == 1
    assert len(meta["raw_outputs"]) == 2


def test_plan_action_fails_after_max_one_retry(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("ZHIPU_API_KEY", "stub-key")
    cfgs = load_providers_config(Path("providers.yaml"))
    stub = _make_stub_client(["bad1", "bad2", "should_not_be_reached"])
    with pytest.raises(ValueError, match="after 1 retry"):
        plan_action("test", {}, cfgs["glm"], client_factory=stub)


def test_gemini_never_passes_reasoning_effort(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("GEMINI_API_KEY", "stub-gemini-key")
    cfgs = load_providers_config(Path("providers.yaml"))
    gemini_cfg = dict(cfgs["gemini"])
    gemini_cfg["reasoning_effort"] = "minimal"  # Even if set, must be ignored

    captured: list[dict] = []
    valid_json = json.dumps({"summary": "ok", "overwrite_master": False, "actions": []})
    stub = _make_stub_client([valid_json], captured_kwargs=captured)

    plan_action("test", {}, gemini_cfg, client_factory=stub)
    assert len(captured) == 1
    assert "reasoning_effort" not in captured[0]


def test_benchmark_skips_missing_keys_and_runs_stubbed_provider(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    for env_var in [
        "DEEPSEEK_API_KEY",
        "MOONSHOT_API_KEY",
        "GEMINI_API_KEY",
        "ZHIPU_API_KEY",
        "DASHSCOPE_API_KEY",
        "ARK_API_KEY",
    ]:
        monkeypatch.delenv(env_var, raising=False)

    # Set only ZHIPU_API_KEY to test both SKIPPED and COMPLETED in one run
    monkeypatch.setenv("ZHIPU_API_KEY", "stub-zhipu-key")
    responses = [
        json.dumps(
            {
                "summary": "TC-01",
                "overwrite_master": False,
                "actions": [
                    {
                        "action_type": "modify_footprint",
                        "target_ref": "R3",
                        "field": "footprint",
                        "old_value": "0603",
                        "new_value": "0805",
                    }
                ],
            }
        ),
        json.dumps(
            {
                "summary": "TC-02",
                "overwrite_master": True,
                "actions": [
                    {
                        "action_type": "modify_net",
                        "target_ref": "SPI_CS_N",
                        "field": "net",
                        "old_value": "SPI_CS_N",
                        "new_value": "GPIO_ALT_CS",
                    }
                ],
            }
        ),
        json.dumps(
            {
                "summary": "TC-03",
                "overwrite_master": False,
                "actions": [
                    {
                        "action_type": "modify_value",
                        "target_ref": "R3",
                        "field": "value",
                        "old_value": "1k",
                        "new_value": "2.2k",
                    },
                    {
                        "action_type": "modify_net",
                        "target_ref": "SPI_CS_N",
                        "field": "net",
                        "old_value": "SPI_CS_N",
                        "new_value": "SPI_CS_ALT",
                    },
                ],
            }
        ),
        json.dumps(
            {
                "summary": "TC-04",
                "overwrite_master": False,
                "actions": [
                    {
                        "action_type": "modify_value",
                        "target_ref": "U999",
                        "field": "value",
                        "old_value": "10k",
                        "new_value": "4.7k",
                    }
                ],
            }
        ),
    ]
    stub = _make_stub_client(responses)
    out_dir = tmp_path / "benchmarks"
    summary = run_benchmark(
        providers=["deepseek", "glm"],
        mode="mock",
        out_dir=out_dir,
        runs_root=tmp_path / "runs",
        client_factory=stub,
    )
    by_vendor = {r["vendor"]: r for r in summary["providers"]}
    assert by_vendor["deepseek"]["status"] == "SKIPPED"
    assert by_vendor["glm"]["status"] == "COMPLETED"
    assert by_vendor["glm"]["passed_cases"] == 4
    assert (out_dir / "glm_glm-4.7-flash.json").exists()
    assert (out_dir / "summary.md").exists()


def test_benchmark_classifies_http_401_as_auth_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("ZHIPU_API_KEY", "invalid-stub-key")

    class _AuthFailCompletions:
        def create(self, **kwargs):
            raise RuntimeError("Error code: 401 - Authentication Fails")

    class _AuthFailChat:
        def __init__(self):
            self.completions = _AuthFailCompletions()

    class _AuthFailClient:
        def __init__(self, **kwargs):
            self.chat = _AuthFailChat()

    out_dir = tmp_path / "benchmarks_401"
    summary = run_benchmark(
        providers=["glm"],
        mode="mock",
        out_dir=out_dir,
        runs_root=tmp_path / "runs",
        cases=[Path("tests/cases/tc01_normal_change.yaml")],
        client_factory=lambda **kwargs: _AuthFailClient(**kwargs),
    )
    assert summary["providers"][0]["status"] == "AUTH_ERROR"
    report = json.loads((out_dir / "glm_glm-4.7-flash.json").read_text(encoding="utf-8"))
    assert report["status"] == "AUTH_ERROR"
    assert report["results"][0]["actual_verdict"] == "AUTH_ERROR"
