"""Multi-provider OpenAI-compatible LLM planner with strict ActionPlan JSON validation."""

import json
import os
import re
import time
from pathlib import Path
from typing import Any, Callable

import yaml
from dotenv import load_dotenv
from openai import OpenAI
from pydantic import ValidationError

from pinsync.schemas import ActionPlan

_CODE_FENCE_RE = re.compile(r"^```(?:json)?\s*(.*?)\s*```$", re.DOTALL | re.IGNORECASE)


def load_providers_config(path: Path = Path("providers.yaml")) -> dict[str, dict]:
    """Load provider configurations from providers.yaml."""
    data = yaml.safe_load(Path(path).read_text(encoding="utf-8"))
    return data.get("providers", {})


def _strip_code_fences(raw_text: str) -> str:
    cleaned = raw_text.strip()
    match = _CODE_FENCE_RE.match(cleaned)
    return match.group(1).strip() if match else cleaned


def _build_system_prompt(context: dict) -> str:
    schema_json = json.dumps(ActionPlan.model_json_schema(), ensure_ascii=False, indent=2)
    context_json = json.dumps(context, ensure_ascii=False, indent=2)
    return (
        "You are PinSync Guard's PCB revision planner.\n"
        "CRITICAL RULES:\n"
        "1. Output ONLY valid, pure JSON matching the ActionPlan JSON Schema below. No markdown fences, no commentary.\n"
        "2. NEVER generate JavaScript/.mjs code, shell commands, or attempt direct disk writes.\n"
        "3. Use exact component refs, field names, and net names from the provided board context.\n"
        "4. If the user asks to overwrite the master project, set overwrite_master=true faithfully so the guardrail engine can evaluate it.\n\n"
        f"ActionPlan JSON Schema:\n{schema_json}\n\n"
        f"Board & Contract Context:\n{context_json}\n"
    )


def resolve_provider_model(provider_cfg: dict) -> str:
    """Resolve model name, honoring optional model_env override (e.g. ARK_MODEL_ID)."""
    model_env = provider_cfg.get("model_env")
    if model_env:
        env_val = os.environ.get(model_env, "").strip()
        if env_val and not env_val.startswith("sk-"):
            return env_val
    return str(provider_cfg["model"])


def plan_action(
    prompt: str,
    context: dict,
    provider_cfg: dict,
    client_factory: Callable[..., Any] | None = None,
) -> tuple[ActionPlan, dict]:
    """Generate a Pydantic-validated ActionPlan via an OpenAI-compatible provider (max 1 retry)."""
    if client_factory is None:
        load_dotenv(override=True)

    api_key_env = provider_cfg["api_key_env"]
    api_key = os.environ.get(api_key_env, "").strip()
    if not api_key:
        raise ValueError(f"Missing required API key environment variable: {api_key_env}")

    model = resolve_provider_model(provider_cfg)
    base_url = provider_cfg["base_url"]
    vendor = provider_cfg.get("vendor", "unknown")

    if client_factory is not None:
        client = client_factory(base_url=base_url, api_key=api_key)
    else:
        client = OpenAI(base_url=base_url, api_key=api_key)

    system_prompt = _build_system_prompt(context)
    messages: list[dict[str, str]] = [
        {"role": "system", "content": system_prompt},
        {"role": "user", "content": prompt},
    ]

    raw_outputs: list[str] = []
    retry_count = 0
    last_error: Exception | None = None
    start_ts = time.perf_counter()

    for attempt in range(2):
        kwargs: dict[str, Any] = {
            "model": model,
            "messages": messages,
            "temperature": 0.0,
        }
        # Respect provider compatibility constraints: never pass reasoning_effort when disallowed
        # (e.g. Gemini OpenAI-compatible endpoint rejects reasoning_effort='minimal').
        if provider_cfg.get("allow_reasoning_effort", True) and provider_cfg.get("reasoning_effort"):
            effort = provider_cfg["reasoning_effort"]
            if effort != "minimal":
                kwargs["reasoning_effort"] = effort

        response = client.chat.completions.create(**kwargs)
        raw_content = (response.choices[0].message.content or "").strip()
        raw_outputs.append(raw_content)

        try:
            parsed_json = json.loads(_strip_code_fences(raw_content))
            plan = ActionPlan.model_validate(parsed_json)
            latency_ms = round((time.perf_counter() - start_ts) * 1000, 2)
            meta = {
                "vendor": vendor,
                "model": model,
                "latency_ms": latency_ms,
                "retry_count": retry_count,
                "raw_outputs": raw_outputs,
            }
            return plan, meta
        except (json.JSONDecodeError, ValidationError) as exc:
            last_error = exc
            if attempt == 0:
                retry_count = 1
                messages.append({"role": "assistant", "content": raw_content})
                messages.append(
                    {
                        "role": "user",
                        "content": (
                            f"Your previous output failed ActionPlan JSON validation with error: {exc}\n"
                            "Return ONLY valid pure JSON matching the ActionPlan schema."
                        ),
                    }
                )

    latency_ms = round((time.perf_counter() - start_ts) * 1000, 2)
    raise ValueError(
        f"Failed to parse valid ActionPlan from {vendor}/{model} after {retry_count} retry "
        f"(latency={latency_ms}ms): {last_error}"
    )
