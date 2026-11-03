"""Bounded, read-only Codex CLI model adapter for paper research.

The subprocess receives only a whitelisted environment and a data-only prompt.
Its working directory is an isolated temporary folder, not the repository.
"""
from __future__ import annotations

import json
import math
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile


class AIProviderError(RuntimeError):
    def __init__(self, category):
        self.category = category
        super().__init__(category)


ALLOWED_ENV = ("PATH", "PATHEXT", "SYSTEMROOT", "WINDIR", "COMSPEC",
               "USERPROFILE", "APPDATA", "LOCALAPPDATA", "HOME", "CODEX_HOME",
               "TEMP", "TMP", "LANG", "CODEX_CA_CERTIFICATE", "SSL_CERT_FILE")


def _clean_env():
    """Preserve local CLI login paths, never pass broker or API credentials."""
    return {key: os.environ[key] for key in ALLOWED_ENV if key in os.environ}


def _estimate_tokens(text):
    return max(1, math.ceil(len(text) / 4))


def _usage_from_events(output):
    latest = None
    for line in output.splitlines():
        try:
            event = json.loads(line)
        except (TypeError, ValueError):
            continue
        if not isinstance(event, dict) or event.get("type") != "turn.completed":
            continue
        usage = event.get("usage")
        if isinstance(usage, dict) and isinstance(usage.get("input_tokens"), int) and \
                isinstance(usage.get("output_tokens"), int) and \
                usage["input_tokens"] >= 0 and usage["output_tokens"] >= 0:
            latest = (usage["input_tokens"], usage["output_tokens"])
    return latest


def _no_tool_activity(output):
    """Reject outputs from any invocation that used an agent tool."""
    for line in output.splitlines():
        try:
            event = json.loads(line)
        except (TypeError, ValueError):
            continue
        if not isinstance(event, dict) or not str(event.get("type", "")).startswith("item."):
            continue
        item = event.get("item") or {}
        if not isinstance(item, dict) or item.get("type") not in ("agent_message", "reasoning"):
            raise AIProviderError("AI_TOOL_ACTIVITY_BLOCKED")


def _matches_schema(value, schema):
    """Validate the JSON Schema subset used by the paper committee."""
    if not isinstance(schema, dict):
        return False
    kind = schema.get("type")
    if kind == "object":
        if not isinstance(value, dict):
            return False
        properties = schema.get("properties", {})
        required = schema.get("required", [])
        if not isinstance(properties, dict) or not isinstance(required, list) or \
                any(not isinstance(key, str) for key in required) or \
                any(key not in value for key in required):
            return False
        if schema.get("additionalProperties") is False and any(
                key not in properties for key in value):
            return False
        if any(not _matches_schema(item, properties[key]) for key, item in value.items()
               if key in properties):
            return False
    elif kind == "array":
        if not isinstance(value, list) or "items" not in schema or any(
                not _matches_schema(item, schema["items"]) for item in value):
            return False
    elif kind == "string":
        if not isinstance(value, str):
            return False
    elif kind == "integer":
        if type(value) is not int:
            return False
    elif kind == "number":
        if type(value) not in (int, float) or not math.isfinite(value):
            return False
    elif kind == "boolean":
        if type(value) is not bool:
            return False
    elif kind == "null":
        if value is not None:
            return False
    else:
        return False
    return "enum" not in schema or value in schema["enum"]


def _failure_category(diagnostic):
    diagnostic = diagnostic.lower()
    return ("AI_USAGE_LIMIT" if any(marker in diagnostic for marker in
            ("usage limit", "usage_limit", "rate limit", "rate_limit",
             "quota", "too many requests", "status 429", "error 429"))
            else "AI_PROCESS_FAILED")


def _turn_failed(output):
    for line in output.splitlines():
        try:
            event = json.loads(line)
        except (TypeError, ValueError):
            continue
        if isinstance(event, dict) and event.get("type") == "turn.failed":
            return True
    return False


class CodexCLIAdapter:
    """One fresh Codex invocation per role; never resumes another role's session."""

    def __init__(self, runtime_dir="trader/state/ai-runtime", executable=None, run=None):
        self.runtime_dir = Path(runtime_dir).resolve()
        self.executable = executable or shutil.which("codex.exe") or shutil.which("codex")
        self.run = run or subprocess.run

    def _auth(self, env):
        if not self.executable:
            raise AIProviderError("CODEX_CLI_MISSING")
        try:
            result = self.run([self.executable, "login", "status"],
                              capture_output=True, text=True, timeout=10, env=env,
                              check=False)
        except (OSError, subprocess.TimeoutExpired) as exc:
            raise AIProviderError("CODEX_AUTH_UNAVAILABLE") from exc
        status = (result.stdout or "") + " " + (result.stderr or "")
        if result.returncode != 0 or re.search(r"api[ -]?key", status, re.I) or \
                not re.search(r"\blogged in using chatgpt\b", status, re.I):
            raise AIProviderError("CHATGPT_LOGIN_REQUIRED")

    def invoke(self, spec, prompt, schema, max_answer_chars=12000):
        if not self.executable:
            raise AIProviderError("CODEX_CLI_MISSING")
        if not isinstance(prompt, str) or not prompt or len(prompt) > spec["max_prompt_chars"]:
            raise AIProviderError("PROMPT_LIMIT")
        provider = spec["provider"]
        if provider not in ("codex_cli", "ollama", "lmstudio"):
            raise AIProviderError("UNSUPPORTED_PROVIDER")
        env = _clean_env()
        if provider == "codex_cli":
            self._auth(env)
        self.runtime_dir.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(prefix="committee-", dir=self.runtime_dir) as temp:
            scratch = Path(temp)
            schema_path = scratch / "schema.json"
            answer_path = scratch / "answer.json"
            schema_path.write_text(json.dumps(schema, allow_nan=False), encoding="utf-8")
            command = [self.executable, "exec", "--sandbox", "read-only",
                       "--ephemeral", "--ignore-user-config", "--skip-git-repo-check",
                       "--json", "--cd", str(scratch),
                       "--config", 'approval_policy="never"',
                       "--output-schema", str(schema_path),
                       "--output-last-message", str(answer_path)]
            if provider != "codex_cli":
                command.extend(["--oss", "--local-provider", provider])
            if spec.get("model"):
                command.extend(["--model", spec["model"]])
            command.append("-")
            try:
                result = self.run(command, input=prompt, capture_output=True, text=True,
                                  timeout=spec["timeout_seconds"], env=env, cwd=scratch,
                                  check=False)
            except subprocess.TimeoutExpired as exc:
                raise AIProviderError("AI_TIMEOUT") from exc
            except OSError as exc:
                raise AIProviderError("AI_PROCESS_UNAVAILABLE") from exc
            diagnostic = (result.stderr or "") + " " + (result.stdout or "")
            if result.returncode != 0 or _turn_failed(result.stdout or ""):
                raise AIProviderError(_failure_category(diagnostic))
            _no_tool_activity(result.stdout or "")
            if not answer_path.is_file() or answer_path.stat().st_size > max_answer_chars:
                raise AIProviderError("AI_OUTPUT_LIMIT_OR_MISSING")
            try:
                raw = answer_path.read_text(encoding="utf-8")
                answer = json.loads(raw)
            except (UnicodeError, ValueError) as exc:
                raise AIProviderError("AI_INVALID_JSON") from exc
            if not isinstance(answer, dict):
                raise AIProviderError("AI_INVALID_JSON")
            if not _matches_schema(answer, schema):
                raise AIProviderError("AI_SCHEMA_INVALID_OUTPUT")
            counted = _usage_from_events(result.stdout or "")
            input_tokens, output_tokens = (counted if counted is not None else
                                           (_estimate_tokens(prompt), _estimate_tokens(raw)))
            return {"answer": answer, "usage": {"input_tokens": input_tokens,
                    "output_tokens": output_tokens,
                    "source": "CODEX_EVENT" if counted is not None else "LOCAL_ESTIMATE"}}
