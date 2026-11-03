"""Bounded read-only AI API adapters for the paper committee."""
from __future__ import annotations

import json
import math
import re
import time
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from pathlib import Path
from urllib.parse import quote
from urllib.request import Request, build_opener, HTTPRedirectHandler, ProxyHandler
from urllib.error import HTTPError, URLError

from .ai_credentials import AIKeyError, get_key, record_health
from .ai_provider import AIProviderError, _estimate_tokens, _matches_schema

ENDPOINTS = {"gemini": "https://generativelanguage.googleapis.com/v1beta",
             "groq": "https://api.groq.com/openai/v1",
             "openrouter": "https://openrouter.ai/api/v1",
             "mistral": "https://api.mistral.ai/v1"}
MODEL_ID = re.compile(r"[A-Za-z0-9._:/-]{1,120}\Z")


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, request, fp, code, msg, headers, newurl):
        return None


class _Response:
    def __init__(self, status_code, content, headers):
        self.status_code, self.content, self.headers = status_code, content, headers

    def json(self):
        return json.loads(self.content)


class _StdClient:
    def request(self, method, url, headers, timeout=15, **kwargs):
        payload = kwargs.get("json")
        body = None if payload is None else json.dumps(payload).encode("utf-8")
        request = Request(url, data=body, headers={"User-Agent":
                          "DayTraderIndia/0.2 (+https://github.com/Navee569/Day-Trader-INDIA)", **headers,
                          **({"Content-Type": "application/json"} if body else {})}, method=method)
        try:
            with build_opener(ProxyHandler({}), _NoRedirect).open(request, timeout=timeout) as response:
                return _Response(response.status, response.read(2_000_001), response.headers)
        except HTTPError as exc:
            return _Response(exc.code, exc.read(2_000_001), exc.headers)


def reasoning_options(provider, model, metadata=None):
    if "image" in model or "audio" in model:
        return ["default"]
    if provider == "gemini" and model.startswith("gemini-3"):
        return ["default", "low", "medium", "high"]
    if provider == "gemini" and model.startswith("gemini-2.5-flash"):
        return ["default", "off", "low", "medium", "high"]
    if provider == "groq" and model in ("openai/gpt-oss-20b", "openai/gpt-oss-120b"):
        return ["default", "low", "medium", "high"]
    if provider == "groq" and model == "qwen/qwen3.8-27b":
        return ["default", "off", "low", "medium", "high"]
    if provider == "openrouter" and metadata:
        params = metadata.get("supported_parameters")
        if isinstance(params, list) and "reasoning" in params:
            controls = ["default", "low", "medium", "high"]
            if isinstance(metadata.get("reasoning"), dict) and \
                    metadata["reasoning"].get("mandatory") is False:
                controls.insert(1, "off")
            return controls
    return ["default"]


def _free_model(provider, model, metadata):
    if provider == "openrouter":
        pricing = metadata.get("pricing") or {}
        try:
            return model.endswith(":free") and all(float(pricing[k]) == 0 for k in
                                                     ("prompt", "completion")) and \
                   float(pricing.get("request", 0)) == 0
        except (ValueError, TypeError, KeyError):
            return False
    return False  # Gemini/Groq listings do not declare per-key free-tier eligibility.


class APIAdapter:
    def __init__(self, root=Path.cwd(), client=None):
        self.root = Path(root)
        self.client = client or _StdClient()
        self._catalog_cache = {}

    def _request(self, provider, method, path, *, payload=None, timeout=15):
        if provider not in ENDPOINTS or not path.startswith("/") or "//" in path or ".." in path:
            raise AIProviderError("UNAPPROVED_ENDPOINT")
        try:
            key = get_key(self.root, provider)
        except AIKeyError as exc:
            raise AIProviderError("AI_KEY_INVALID") from exc
        if not key:
            raise AIProviderError("AI_KEY_MISSING")
        headers = {"Accept": "application/json", "Authorization": f"Bearer {key}"}
        if provider == "gemini":
            headers.pop("Authorization")
            headers["x-goog-api-key"] = key
        try:
            response = self.client.request(method, ENDPOINTS[provider] + path,
                                           headers=headers, json=payload, timeout=timeout)
        except TimeoutError as exc:
            record_health(self.root, provider, "AI_TIMEOUT")
            raise AIProviderError("AI_TIMEOUT") from exc
        except URLError as exc:
            category = "AI_TIMEOUT" if isinstance(exc.reason, TimeoutError) else "AI_NETWORK_ERROR"
            record_health(self.root, provider, category)
            raise AIProviderError(category) from exc
        except OSError as exc:
            record_health(self.root, provider, "AI_NETWORK_ERROR")
            raise AIProviderError("AI_NETWORK_ERROR") from exc
        category = ("AI_RATE_LIMIT" if response.status_code == 429 else
                    "AI_AUTH_FAILED" if response.status_code in (401, 403) else
                    "AI_MODEL_OR_REQUEST_INVALID" if response.status_code in (400, 404, 422) else
                    "AI_PROVIDER_UNAVAILABLE" if response.status_code >= 500 else None)
        if category:
            record_health(self.root, provider, category)
            error = AIProviderError(category)
            if response.status_code == 429:
                try:
                    seconds = float(response.headers.get("Retry-After", "60"))
                    if not math.isfinite(seconds):
                        raise ValueError("nonfinite retry delay")
                    error.retry_after = min(max(seconds, 1), 3600)
                except ValueError:
                    try:
                        date = parsedate_to_datetime(response.headers["Retry-After"])
                        error.retry_after = min(max((date - datetime.now(timezone.utc)).total_seconds(), 1), 3600)
                    except (KeyError, TypeError, ValueError, OverflowError):
                        error.retry_after = 60
            raise error
        if response.status_code != 200 or len(response.content) > 2_000_000:
            record_health(self.root, provider, "AI_RESPONSE_INVALID")
            raise AIProviderError("AI_RESPONSE_INVALID")
        headers = {str(name).lower(): str(value) for name, value in response.headers.items()}
        quota = None
        for name in ("x-ratelimit-remaining-requests", "x-ratelimit-remaining"):
            value = headers.get(name, "")
            if value.isdecimal():
                quota = {"remaining_requests": int(value), "source_header": name}
                break
        try:
            data = response.json()
        except ValueError as exc:
            record_health(self.root, provider, "AI_INVALID_JSON")
            raise AIProviderError("AI_INVALID_JSON") from exc
        if not isinstance(data, dict):
            record_health(self.root, provider, "AI_RESPONSE_INVALID")
            raise AIProviderError("AI_RESPONSE_INVALID")
        return data, quota

    def models(self, provider):
        if provider not in ENDPOINTS:
            raise AIProviderError("UNSUPPORTED_PROVIDER")
        cached = self._catalog_cache.get(provider)
        if cached and time.monotonic() - cached[0] < 300:
            return cached[1]
        path = "/models"
        data, _ = self._request(provider, "GET", path)
        rows = data.get("models" if provider == "gemini" else "data", [])
        if not isinstance(rows, list):
            raise AIProviderError("AI_RESPONSE_INVALID")
        if provider == "gemini":
            for _ in range(19):
                token = data.get("nextPageToken")
                if not token:
                    break
                if not isinstance(token, str) or len(token) > 512:
                    raise AIProviderError("AI_RESPONSE_INVALID")
                data, _ = self._request(provider, "GET", "/models?pageToken=" + quote(token, safe=""))
                page = data.get("models", [])
                if not isinstance(page, list):
                    raise AIProviderError("AI_RESPONSE_INVALID")
                rows.extend(page)
        result = []
        for row in rows[:1000]:
            if not isinstance(row, dict):
                continue
            model = row.get("name" if provider == "gemini" else "id", "")
            if not isinstance(model, str):
                continue
            if provider == "gemini" and model.startswith("models/"):
                model = model[7:]
            if not MODEL_ID.fullmatch(model):
                continue
            params = row.get("supported_parameters")
            result.append({"id": model, "context": row.get("context_length") or
                           row.get("inputTokenLimit") or row.get("context_window"),
                           "structured_output": ("schema" if isinstance(params, list) and
                               "structured_outputs" in params else "json_object" if
                               isinstance(params, list) and "response_format" in params else "unknown"),
                           "free_tier": "verified" if _free_model(provider, model, row)
                           else "unknown", "reasoning_options": reasoning_options(provider, model, row)})
        self._catalog_cache[provider] = (time.monotonic(), result)
        return result

    def invoke(self, spec, prompt, schema, max_answer_chars=12000):
        provider, model = spec["provider"], spec.get("model")
        if provider not in ENDPOINTS or not isinstance(model, str) or not MODEL_ID.fullmatch(model):
            raise AIProviderError("AI_MODEL_REQUIRED")
        if not isinstance(prompt, str) or not prompt or len(prompt) > spec["max_prompt_chars"]:
            raise AIProviderError("PROMPT_LIMIT")
        if not spec.get("free_tier_confirmed"):
            raise AIProviderError("FREE_TIER_CONFIRMATION_REQUIRED")
        if provider == "openrouter":
            listing = next((row for row in self.models(provider) if row["id"] == model), None)
            if listing is None or listing["free_tier"] != "verified":
                raise AIProviderError("PAID_OR_UNVERIFIED_MODEL_BLOCKED")
        reasoning = spec.get("reasoning", "default")
        options = listing["reasoning_options"] if provider == "openrouter" else reasoning_options(provider, model)
        if reasoning not in options:
            raise AIProviderError("AI_REASONING_UNSUPPORTED")
        max_tokens = max(256, min(8192, max_answer_chars // 4))
        if provider == "gemini":
            path = "/models/" + quote(model, safe=".-") + ":generateContent"
            body = {"contents": [{"role": "user", "parts": [{"text": prompt}]}],
                    "generationConfig": {"responseMimeType": "application/json",
                                         "responseJsonSchema": schema,
                                         "maxOutputTokens": max_tokens}}
            if reasoning != "default":
                body["generationConfig"]["thinkingConfig"] = (
                    {"thinkingLevel": reasoning.upper()} if model.startswith("gemini-3") else
                    {"thinkingBudget": {"off": 0, "low": 1024, "medium": 4096,
                                        "high": 8192}[reasoning]})
        else:
            path = "/chat/completions"
            body = {"model": model, "messages": [{"role": "user", "content": prompt}],
                    "max_tokens" if provider == "mistral" else "max_completion_tokens": max_tokens,
                    "response_format": {"type": "json_object"}}
            if provider == "mistral":
                body["response_format"] = {"type": "json_schema", "json_schema":
                    {"name": "paper_committee", "strict": True, "schema": schema}}
            if provider == "groq" and model in ("openai/gpt-oss-20b",
                    "openai/gpt-oss-120b", "qwen/qwen3.8-27b"):
                body["response_format"] = {"type": "json_schema", "json_schema":
                    {"name": "paper_committee", "strict": True, "schema": schema}}
            if reasoning != "default":
                if provider == "groq":
                    body["reasoning_effort"] = "none" if reasoning == "off" else reasoning
                    body["reasoning_format"] = "hidden"
                else:
                    body["reasoning"] = ({"enabled": False} if reasoning == "off" else
                                         {"effort": reasoning})
            if provider == "openrouter":
                body["provider"] = {"allow_fallbacks": False, "require_parameters": True}
                if listing["structured_output"] == "schema":
                    body["response_format"] = {"type": "json_schema", "json_schema":
                        {"name": "paper_committee", "strict": True, "schema": schema}}
        data, quota = self._request(provider, "POST", path, payload=body,
                                    timeout=spec["timeout_seconds"])
        try:
            if provider == "gemini":
                raw = data["candidates"][0]["content"]["parts"][0]["text"]
                usage = data.get("usageMetadata") or {}
            else:
                raw = data["choices"][0]["message"]["content"]
                usage = data.get("usage") or {}
            if not isinstance(usage, dict):
                raise ValueError("invalid usage response")
            if provider == "gemini":
                counts = (usage.get("promptTokenCount"), usage.get("candidatesTokenCount"))
            else:
                counts = (usage.get("prompt_tokens"), usage.get("completion_tokens"))
            if not isinstance(raw, str) or len(raw) > max_answer_chars:
                record_health(self.root, provider, "AI_OUTPUT_LIMIT_OR_MISSING")
                raise AIProviderError("AI_OUTPUT_LIMIT_OR_MISSING")
            answer = json.loads(raw)
        except (ValueError, TypeError, KeyError, IndexError) as exc:
            record_health(self.root, provider, "AI_INVALID_JSON")
            raise AIProviderError("AI_INVALID_JSON") from exc
        if not _matches_schema(answer, schema):
            record_health(self.root, provider, "AI_SCHEMA_INVALID_OUTPUT")
            raise AIProviderError("AI_SCHEMA_INVALID_OUTPUT")
        reported = all(type(n) is int and n >= 0 for n in counts)
        record_health(self.root, provider, success=True)
        return {"answer": answer, "usage": {"input_tokens": counts[0] if reported else
                _estimate_tokens(prompt), "output_tokens": counts[1] if reported else
                _estimate_tokens(raw), "source": "PROVIDER" if reported else "LOCAL_ESTIMATE",
                "quota": quota}}


class RoutedAdapter:
    def __init__(self, root=Path.cwd(), local=None, external=None):
        from .ai_provider import CodexCLIAdapter
        self.local = local or CodexCLIAdapter()
        self.external = external or APIAdapter(root)

    def invoke(self, spec, prompt, schema, max_answer_chars=12000):
        target = self.external if spec["provider"] in ENDPOINTS else self.local
        return target.invoke(spec, prompt, schema, max_answer_chars)
