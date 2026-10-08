from __future__ import annotations

import json
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from .cli_client import UNTRUSTED_INPUT_PREAMBLE, CLIClient
from .images import PreparedImage


class ClaudeCLIClient(CLIClient):
    provider_name = "claude_cli"
    provider_label = "Claude CLI"
    base_args = ("--safe-mode", "--setting-sources", "")
    stripped_env_keys = (
        "ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "ANTHROPIC_BASE_URL", "CLAUDE_CODE_OAUTH_TOKEN",
        "CLAUDE_CODE_USE_BEDROCK", "CLAUDE_CODE_USE_VERTEX", "CLAUDE_CODE_USE_FOUNDRY",
        "CLAUDE_CODE_SIMPLE",
    )
    # Both streams may contain mail or generated text, including on errors.
    failure_hint = "Check claude auth status, subscription quota, and CLI compatibility."

    def _invoke_json(self, args: list[str], *, cwd: Path, input_text: str = "") -> dict[str, Any]:
        result = self._invoke(args, cwd=cwd, input_text=input_text)
        try:
            output = json.loads(result.stdout)
        except ValueError as exc:
            raise RuntimeError("Claude CLI returned invalid JSON output.") from exc
        if not isinstance(output, dict):
            raise RuntimeError("Claude CLI returned non-object JSON output.")
        return output

    def _check(self, root: Path) -> None:
        auth = self._invoke_json(["auth", "status"], cwd=root)
        if auth.get("loggedIn") is not True or auth.get("authMethod") != "claude.ai":
            raise RuntimeError("Claude CLI requires a Claude subscription login. Run claude auth login manually.")

    def _complete_json(
        self, *, model: str, instructions: str, payload: dict[str, Any],
        schema_name: str, schema: dict[str, Any], images: Sequence[PreparedImage] = (),
    ) -> dict[str, Any]:
        with self._workspace() as root:
            instruction_path = root / "instructions.txt"
            instruction_path.write_text(UNTRUSTED_INPUT_PREAMBLE + instructions, encoding="utf-8")
            output = self._invoke_json([
                "--print", "--model", model, "--output-format", "json",
                "--json-schema", json.dumps(schema, ensure_ascii=False),
                "--system-prompt-file", str(instruction_path),
                "--tools", "", "--strict-mcp-config", "--mcp-config", '{"mcpServers":{}}',
                "--disable-slash-commands", "--no-chrome", "--no-session-persistence",
                "--permission-mode", "dontAsk",
            ], cwd=root, input_text=json.dumps(payload, ensure_ascii=False))
            if (output.get("type") != "result" or output.get("subtype") != "success"
                    or output.get("is_error") is not False or output.get("permission_denials")):
                raise RuntimeError("Claude CLI did not complete its task (authentication, quota, or service error).")
            structured = output.get("structured_output")
            if not isinstance(structured, dict):
                raise RuntimeError(f"Claude CLI returned missing or invalid structured output for '{schema_name}'.")
            return structured
