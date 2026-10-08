from __future__ import annotations

import json
import logging
import re
from collections.abc import Sequence
from pathlib import Path
from typing import Any

import yaml

from .cli_client import UNTRUSTED_INPUT_PREAMBLE, CLIClient
from .images import PreparedImage


LOGGER = logging.getLogger(__name__)
VERIFIED_VERSION = "1.2.13"


class AntigravityCLIClient(CLIClient):
    provider_name = "antigravity_cli"
    provider_label = "Antigravity CLI"
    stripped_env_keys = (
        "GEMINI_API_KEY", "GOOGLE_API_KEY", "GEMINI_BASE_URL", "GOOGLE_GEMINI_BASE_URL",
        "AGY_ADC_AUTH", "ANTIGRAVITY_AGENT", "ANTIGRAVITY_PROJECT_ID",
        "ANTIGRAVITY_LS_ADDRESS", "ANTIGRAVITY_CSRF_TOKEN", "ANTIGRAVITY_APP_DATA_DIR",
    )
    stripped_env_prefixes = ("AGY_LLM_GATEWAY_",)
    # Both streams can contain private mail, including on errors.
    failure_hint = "Check the saved Google login, quota, and CLI compatibility."

    def _check(self, root: Path) -> None:
        version = self._invoke(["--version"], cwd=root).stdout.strip()
        if not re.fullmatch(r"\d+\.\d+\.\d+", version) or tuple(map(int, version.split("."))) < (1, 2, 13):
            raise RuntimeError("Antigravity CLI 1.2.13 or newer is required for isolated custom agents.")
        if version != VERIFIED_VERSION:
            LOGGER.warning("Antigravity version %s differs from verified %s; rerun the opt-in acceptance test.",
                           version, VERIFIED_VERSION)

    def _complete_json(
        self, *, model: str, instructions: str, payload: dict[str, Any],
        schema_name: str, schema: dict[str, Any], images: Sequence[PreparedImage] = (),
    ) -> dict[str, Any]:
        with self._workspace() as root:
            agent_dir = root / ".agents" / "agents" / "dropline-text"
            agent_dir.mkdir(parents=True)
            metadata = {
                "name": "dropline-text", "description": "One isolated dropline text task.",
                "tools": ["finish"], "mainAgent": True, "subagent": False,
                "inheritCustomizations": False, "excludeDefaultComponents": True,
                "commandExecutionPolicy": "off",
            }
            (agent_dir / "agent.md").write_text(
                "---\n" + yaml.safe_dump(metadata) + "---\n# System Prompt\n"
                + UNTRUSTED_INPUT_PREAMBLE.rstrip("\n")
                + " Complete the task using only finish with the requested structured output.\n" + instructions,
                encoding="utf-8",
            )
            schema_path = root / "schema.json"
            schema_path.write_text(json.dumps(schema, ensure_ascii=False), encoding="utf-8")
            stdout = self._invoke([
                "--agent", "dropline-text", "--model", model,
                "--disable-slash-commands", "--sandbox",
                "--input-format", "stream-json", "--output-format", "stream-json",
                "--json-schema", str(schema_path), "--print-timeout", f"{self.config.timeout_seconds}s",
            ], cwd=root, input_text=json.dumps({
                "event": "user", "message": {"content": json.dumps(payload, ensure_ascii=False)},
            }, ensure_ascii=False) + "\n").stdout
            return _structured_result(stdout, schema_name)


def _structured_result(stdout: str, schema_name: str) -> dict[str, Any]:
    try:
        events = [json.loads(line) for line in stdout.splitlines() if line.strip()]
    except ValueError as exc:
        raise RuntimeError("Antigravity CLI returned invalid JSONL output.") from exc
    if any(not isinstance(event, dict) for event in events):
        raise RuntimeError("Antigravity CLI returned invalid JSONL output.")
    results = []
    for event in events:
        if event.get("event") == "result":
            results.append(event.get("result"))
        elif event.get("event") == "step_update":
            step = event.get("step_update")
            finish_call = (isinstance(step, dict) and step.get("step_type") == "tool"
                           and step.get("tool_name") == "finish")
            if (not isinstance(step, dict) or step.get("state") == "ERROR"
                    or (not finish_call and step.get("step_type") not in
                        {"user_input", "agent_response", "finish", "checkpoint"})):
                raise RuntimeError("Antigravity CLI reported an error or an unexpected tool; restricted invocation failed.")
        elif event.get("event") != "init":
            raise RuntimeError("Antigravity CLI returned an unexpected event.")
    if (len(results) != 1 or not isinstance(results[0], dict)
            or results[0].get("status") != "SUCCESS" or results[0].get("error")):
        raise RuntimeError("Antigravity CLI did not complete its task (authentication, quota, or service error).")
    output = results[0].get("structured_output")
    if not isinstance(output, dict):
        raise RuntimeError(f"Antigravity CLI returned missing or invalid structured output for '{schema_name}'.")
    return output
