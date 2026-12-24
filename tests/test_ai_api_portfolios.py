"""Offline AI provider and safe paper portfolio transition tests."""
import json
import asyncio
import importlib.util
import os
from datetime import timedelta
from datetime import datetime
from pathlib import Path
import tempfile
import unittest
import uuid
from unittest.mock import patch
from urllib.error import URLError

from tests.nifty500_fixture import allow_synthetic_nifty500
from india_trader.ai_api_providers import APIAdapter, _Response, _StdClient
from india_trader.ai_credentials import save_key, get_key, remove_key, status
from india_trader.ai_provider import AIProviderError
from india_trader.ai_committee import AICommittee, CommitteeError, _blank_state, load_config as load_ai_config
from india_trader.core import IST
from india_trader.paper_lifecycle import PaperLifecycle, _blank, _save, load_config
from india_trader.paper_portfolios import (start_new, list_portfolios,
    archived_portfolio, recover_transition, PortfolioError)
from india_trader.entry_control import read_control, control_path
from india_trader.web_settings import save_settings, load_settings
from india_trader.deployment_backup import backup_archive, restore_archive
from tests.test_paper_lifecycle import DAY, FakeManager, FakeSectors, decision, signal


SCHEMA = {"type": "object", "properties": {"ok": {"type": "boolean"}},
          "required": ["ok"], "additionalProperties": False}


def test_directory():
    path = Path.cwd() / "trader/test-tmp"
    path.mkdir(parents=True, exist_ok=True)
    return tempfile.TemporaryDirectory(dir=path)


class FakeClient:
    def __init__(self, responses):
        self.responses = list(responses)
        self.calls = []

    def request(self, method, url, headers, json=None, timeout=15):
        self.calls.append((method, url, headers, json, timeout))
        result = self.responses.pop(0)
        if isinstance(result, Exception):
            raise result
        return result


def response(body, code=200, headers=None):
    return _Response(code, json.dumps(body).encode(), headers or {})


class AIAPITests(unittest.TestCase):
    def setUp(self):
        self.temp = test_directory()
        self.root = Path(self.temp.name)
        for name in ("gemini", "groq", "openrouter", "mistral"):
            save_key(self.root, name, {"key": name + "-test-key-0123456789"})
        self.spec = {"provider": "gemini", "model": "gemini-2.5-flash", "reasoning": "off",
                     "free_tier_confirmed": True, "max_prompt_chars": 2000,
                     "timeout_seconds": 15}

    def tearDown(self):
        self.temp.cleanup()

    def test_keys_are_private_and_rotate_remove(self):
        key = get_key(self.root, "gemini")
        self.assertNotIn(key, json.dumps(status(self.root)))
        save_key(self.root, "gemini", {"key": "replacement-key-0123456789"})
        self.assertEqual(get_key(self.root, "gemini"), "replacement-key-0123456789")
        remove_key(self.root, "gemini")
        self.assertFalse(status(self.root)["gemini"]["configured"])

    def test_http_client_identifies_app_to_provider(self):
        class Reply:
            status, headers = 200, {}
            def __enter__(self):
                return self
            def __exit__(self, *_):
                return False
            def read(self, _):
                return b'{}'
        class Opener:
            request = None
            def open(self, request, timeout):
                self.request = request
                return Reply()
        opener = Opener()
        with patch("india_trader.ai_api_providers.build_opener", return_value=opener):
            _StdClient().request("GET", "https://api.groq.com/openai/v1/models",
                                 headers={"Accept": "application/json"})
        self.assertIn("DayTraderIndia", opener.request.get_header("User-agent"))

    def test_gemini_json_and_thinking_budget(self):
        client = FakeClient([response({"candidates": [{"content": {"parts": [{"text": '{"ok":true}'}]}}],
                                       "usageMetadata": {"promptTokenCount": 3, "candidatesTokenCount": 4}})])
        result = APIAdapter(self.root, client).invoke(self.spec, "simple", SCHEMA, 1000)
        self.assertTrue(result["answer"]["ok"])
        self.assertEqual(result["usage"]["source"], "PROVIDER")
        self.assertEqual(client.calls[0][3]["generationConfig"]["thinkingConfig"], {"thinkingBudget": 0})
        self.assertEqual(client.calls[0][3]["generationConfig"]["responseJsonSchema"], SCHEMA)
        self.assertNotIn(get_key(self.root, "gemini"), str(client.calls[0][3]))

    def test_groq_request_and_schema_failure(self):
        spec = {**self.spec, "provider": "groq", "model": "openai/gpt-oss-20b", "reasoning": "high"}
        client = FakeClient([response({"choices": [{"message": {"content": '{"ok":true}'}}]},
                                      headers={"x-ratelimit-remaining-requests": "21"})])
        result = APIAdapter(self.root, client).invoke(spec, "simple", SCHEMA, 1000)
        self.assertTrue(result["answer"]["ok"])
        self.assertEqual(result["usage"]["quota"]["remaining_requests"], 21)
        self.assertEqual(client.calls[0][3]["reasoning_effort"], "high")
        self.assertEqual(client.calls[0][3]["response_format"]["json_schema"]["schema"], SCHEMA)
        bad = FakeClient([response({"choices": [{"message": {"content": '{"ok":"yes"}'}}]})])
        with self.assertRaisesRegex(AIProviderError, "AI_SCHEMA_INVALID_OUTPUT"):
            APIAdapter(self.root, bad).invoke(spec, "simple", SCHEMA, 1000)

    def test_mistral_key_catalog_and_strict_schema_request(self):
        spec = {**self.spec, "provider": "mistral", "model": "mistral-small-latest",
                "reasoning": "default"}
        client = FakeClient([response({"data": [{"id": "mistral-small-latest"}]}),
                             response({"choices": [{"message": {"content": '{"ok":true}'}}],
                                       "usage": {"prompt_tokens": 3, "completion_tokens": 4}})])
        adapter = APIAdapter(self.root, client)
        self.assertEqual(adapter.models("mistral")[0]["id"], "mistral-small-latest")
        self.assertEqual(adapter.models("mistral")[0]["free_tier"], "unknown")
        self.assertTrue(adapter.invoke(spec, "simple", SCHEMA, 1000)["answer"]["ok"])
        self.assertEqual(client.calls[0][1], "https://api.mistral.ai/v1/models")
        self.assertEqual(client.calls[1][1], "https://api.mistral.ai/v1/chat/completions")
        self.assertEqual(client.calls[1][3]["response_format"], {"type": "json_schema",
            "json_schema": {"name": "paper_committee", "strict": True, "schema": SCHEMA}})
        self.assertIn("max_tokens", client.calls[1][3])
        self.assertNotIn("max_completion_tokens", client.calls[1][3])
        self.assertNotIn(get_key(self.root, "mistral"), str(client.calls[1][3]))

    def test_openrouter_requires_verified_free_model(self):
        catalog = {"data": [{"id": "vendor/model:free", "pricing": {"prompt": "0", "completion": "0"},
                             "supported_parameters": ["reasoning"]}]}
        spec = {**self.spec, "provider": "openrouter", "model": "vendor/model:free", "reasoning": "medium"}
        client = FakeClient([response(catalog), response({"choices": [{"message": {"content": '{"ok":true}'}}]})])
        APIAdapter(self.root, client).invoke(spec, "simple", SCHEMA, 1000)
        self.assertFalse(client.calls[1][3]["provider"]["allow_fallbacks"])
        self.assertEqual(client.calls[1][3]["reasoning"], {"effort": "medium"})
        paid = FakeClient([response({"data": [{"id": "vendor/model:free", "pricing":
                                                {"prompt": "0.1", "completion": "0"}}]})])
        with self.assertRaisesRegex(AIProviderError, "PAID_OR_UNVERIFIED_MODEL_BLOCKED"):
            APIAdapter(self.root, paid).invoke(spec, "simple", SCHEMA, 1000)
        self.assertEqual(len(paid.calls), 1)
        fee = FakeClient([response({"data": [{"id": "vendor/model:free", "pricing":
                                              {"prompt": "0", "completion": "0", "request": "0.01"}}]})])
        with self.assertRaisesRegex(AIProviderError, "PAID_OR_UNVERIFIED_MODEL_BLOCKED"):
            APIAdapter(self.root, fee).invoke(spec, "simple", SCHEMA, 1000)

    def test_openrouter_uses_schema_only_when_catalog_advertises_it(self):
        catalog = {"data": [{"id": "vendor/model:free", "pricing":
            {"prompt": "0", "completion": "0", "request": "0"},
            "supported_parameters": ["reasoning", "response_format", "structured_outputs"],
            "reasoning": {"mandatory": False}}]}
        spec = {**self.spec, "provider": "openrouter", "model": "vendor/model:free",
                "reasoning": "off"}
        client = FakeClient([response(catalog), response({"choices":
            [{"message": {"content": '{"ok":true}'}}]})])
        APIAdapter(self.root, client).invoke(spec, "simple", SCHEMA, 1000)
        self.assertEqual(client.calls[1][3]["response_format"]["json_schema"]["schema"], SCHEMA)
        self.assertEqual(client.calls[1][3]["reasoning"], {"enabled": False})

    def test_gemini_model_pagination_and_free_status_unknown(self):
        client = FakeClient([response({"models": [{"name": "models/gemini-2.5-flash"}],
                                       "nextPageToken": "next/page"}),
                             response({"models": [{"name": "models/gemini-3-flash"}]})])
        listing = APIAdapter(self.root, client).models("gemini")
        self.assertEqual([item["id"] for item in listing], ["gemini-2.5-flash", "gemini-3-flash"])
        self.assertEqual(client.calls[1][1].split("?")[1], "pageToken=next%2Fpage")
        self.assertTrue(all(item["free_tier"] == "unknown" for item in listing))

    def test_auth_rate_limit_timeout_and_unsupported_reasoning(self):
        for code, category in ((401, "AI_AUTH_FAILED"), (429, "AI_RATE_LIMIT"), (503, "AI_PROVIDER_UNAVAILABLE")):
            client = FakeClient([response({}, code, {"Retry-After": "75"})])
            with self.assertRaisesRegex(AIProviderError, category) as found:
                APIAdapter(self.root, client).invoke(self.spec, "simple", SCHEMA, 1000)
            if code == 429:
                self.assertEqual(found.exception.retry_after, 75)
        with self.assertRaisesRegex(AIProviderError, "AI_RATE_LIMIT") as found:
            APIAdapter(self.root, FakeClient([response({}, 429, {"Retry-After": "NaN"})])).invoke(
                self.spec, "simple", SCHEMA, 1000)
        self.assertEqual(found.exception.retry_after, 60)
        with self.assertRaisesRegex(AIProviderError, "AI_TIMEOUT"):
            APIAdapter(self.root, FakeClient([URLError(TimeoutError())])).invoke(
                self.spec, "simple", SCHEMA, 1000)
        with self.assertRaisesRegex(AIProviderError, "AI_REASONING_UNSUPPORTED"):
            APIAdapter(self.root, FakeClient([])).invoke({**self.spec, "model": "other", "reasoning": "high"},
                                                       "simple", SCHEMA, 1000)

    def test_missing_key_invalid_model_malformed_timeout_and_recovery(self):
        remove_key(self.root, "gemini")
        with self.assertRaisesRegex(AIProviderError, "AI_KEY_MISSING"):
            APIAdapter(self.root, FakeClient([])).invoke(self.spec, "simple", SCHEMA, 1000)
        save_key(self.root, "gemini", {"key": "gemini-test-key-0123456789"})
        for client, expected in ((FakeClient([response({}, 404)]), "AI_MODEL_OR_REQUEST_INVALID"),
                                 (FakeClient([_Response(200, b'not json', {})]), "AI_INVALID_JSON"),
                                 (FakeClient([TimeoutError()]), "AI_TIMEOUT")):
            with self.assertRaisesRegex(AIProviderError, expected):
                APIAdapter(self.root, client).invoke(self.spec, "simple", SCHEMA, 1000)
        client = FakeClient([response({}, 429), response({"candidates": [{"content":
            {"parts": [{"text": '{"ok":true}'}]}}]})])
        adapter = APIAdapter(self.root, client)
        with self.assertRaisesRegex(AIProviderError, "AI_RATE_LIMIT"):
            adapter.invoke(self.spec, "simple", SCHEMA, 1000)
        self.assertTrue(adapter.invoke(self.spec, "simple", SCHEMA, 1000)["answer"]["ok"])
        self.assertEqual(status(self.root)["gemini"]["status"], "READY")

    def test_each_provider_http_and_output_failures(self):
        catalog = response({"data": [{"id": "vendor/model:free", "pricing":
                                       {"prompt": "0", "completion": "0", "request": "0"}}]})
        specs = {"gemini": self.spec,
                 "groq": {**self.spec, "provider": "groq", "model": "openai/gpt-oss-20b",
                          "reasoning": "default"},
                 "mistral": {**self.spec, "provider": "mistral",
                             "model": "mistral-small-latest", "reasoning": "default"},
                 "openrouter": {**self.spec, "provider": "openrouter",
                                "model": "vendor/model:free", "reasoning": "default"}}
        for provider, spec in specs.items():
            for failure, expected in ((response({}, 401), "AI_AUTH_FAILED"),
                                      (response({}, 404), "AI_MODEL_OR_REQUEST_INVALID"),
                                      (response({}, 429), "AI_RATE_LIMIT"),
                                      (response({}, 503), "AI_PROVIDER_UNAVAILABLE"),
                                      (_Response(200, b'broken', {}), "AI_INVALID_JSON"),
                                      (TimeoutError(), "AI_TIMEOUT")):
                with self.subTest(provider=provider, expected=expected):
                    replies = ([catalog] if provider == "openrouter" else []) + [failure]
                    with self.assertRaisesRegex(AIProviderError, expected):
                        APIAdapter(self.root, FakeClient(replies)).invoke(spec, "simple", SCHEMA, 1000)
            malformed = (response({"candidates": [{"content": {"parts": [{"text": '{"ok":"yes"}'}]}}]})
                         if provider == "gemini" else
                         response({"choices": [{"message": {"content": '{"ok":"yes"}'}}]}))
            replies = ([catalog] if provider == "openrouter" else []) + [malformed]
            with self.subTest(provider=provider, expected="schema"):
                with self.assertRaisesRegex(AIProviderError, "AI_SCHEMA_INVALID_OUTPUT"):
                    APIAdapter(self.root, FakeClient(replies)).invoke(spec, "simple", SCHEMA, 1000)


class PaperPortfolioTests(unittest.TestCase):
    def setUp(self):
        allow_synthetic_nifty500(self)
        self.temp = test_directory()
        self.root = Path(self.temp.name)
        (self.root / "examples").mkdir()
        source = Path.cwd() / "examples/paper_lifecycle_config.json"
        (self.root / "examples/paper_lifecycle_config.json").write_bytes(source.read_bytes())
        self.cfg = load_settings(self.root, "paper")
        # Portfolio fixtures enter through their supplied committee decisions.
        self.cfg["ai_debate_enabled"] = True
        save_settings(self.root, "paper", self.cfg)
        self.path = self.root / "trader/state/paper-lifecycle.json"
        _save(self.path, _blank(load_config(self.root / "trader/settings/paper_lifecycle.json")))

    def tearDown(self):
        self.temp.cleanup()

    def test_archive_new_capital_idempotency_and_history(self):
        original = self.path.read_bytes()
        request = {"initial_capital_inr": 25000, "confirmation": "START NEW PAPER PORTFOLIO",
                   "request_id": str(uuid.uuid4())}
        result = start_new(self.root, request)
        self.assertTrue(read_control(control_path(self.path))["halted"])
        self.assertEqual(json.loads(self.path.read_text())["cash_inr"], 25000)
        self.assertEqual(load_settings(self.root, "paper")["initial_capital_inr"], 25000)
        self.assertEqual(list_portfolios(self.root)["active"]["id"], result["id"])
        archive = self.root / "trader/archive/paper-portfolios" / result["archived_id"]
        self.assertEqual((archive / "ledger.json").read_bytes(), original)
        self.assertEqual(archived_portfolio(self.root, result["archived_id"])["manifest"]["trade_count"], 0)
        self.assertTrue(start_new(self.root, request)["already_created"])
        self.assertEqual(len(list_portfolios(self.root)["archived"]), 1)

    def test_invalid_confirmation_and_open_position_refuse_without_reset(self):
        with self.assertRaises(PortfolioError):
            start_new(self.root, {"initial_capital_inr": 10000, "confirmation": "wrong",
                                  "request_id": str(uuid.uuid4())})
        original = self.path.read_bytes()
        with self.assertRaises(PortfolioError):
            start_new(self.root, {"initial_capital_inr": 1.001, "confirmation": "START NEW PAPER PORTFOLIO",
                                  "request_id": str(uuid.uuid4())})
        self.assertEqual(self.path.read_bytes(), original)
        with self.assertRaisesRegex(PortfolioError, "invalid starting capital"):
            start_new(self.root, {"initial_capital_inr": "not a number",
                                  "confirmation": "START NEW PAPER PORTFOLIO",
                                  "request_id": str(uuid.uuid4())})

    def test_malformed_paper_setting_is_rejected_without_replacing_config(self):
        self.path.unlink()
        settings_path = self.root / "trader/settings/paper_lifecycle.json"
        before = settings_path.read_bytes()
        with self.assertRaisesRegex(ValueError, "invalid numeric settings"):
            save_settings(self.root, "paper", {**self.cfg,
                "initial_capital_inr": "invalid amount"})
        self.assertEqual(settings_path.read_bytes(), before)

    def test_closed_trade_history_and_charges_are_archived(self):
        engine = self.root / "trader/state/market-engine.json"
        committee = self.root / "trader/state/ai-committee.json"
        engine.write_text(json.dumps({"day": DAY.date().isoformat(), "signals": [signal()],
                                      "orders_possible": False}), encoding="utf-8")
        committee.write_text(json.dumps({"day": DAY.date().isoformat(), "decisions": [decision()],
                                         "last_run": {"status": "DECISIONS_RECORDED"},
                                         "orders_possible": False}), encoding="utf-8")
        manager = FakeManager()
        lifecycle = PaperLifecycle(load_config(self.root / "trader/settings/paper_lifecycle.json"),
                                   self.path, manager, sector_resolver=FakeSectors())
        lifecycle.cycle(DAY, engine, committee)
        manager.price = 99
        committee.unlink()
        lifecycle.cycle(DAY + timedelta(minutes=1), engine, committee)
        before = self.path.read_bytes()
        saved = json.loads(before)
        self.assertEqual(len(saved["trades"]), 1)
        request = {"initial_capital_inr": 50000, "confirmation": "START NEW PAPER PORTFOLIO",
                   "request_id": str(uuid.uuid4())}
        result = start_new(self.root, request)
        archive = self.root / "trader/archive/paper-portfolios" / result["archived_id"]
        self.assertEqual((archive / "ledger.json").read_bytes(), before)
        view = archived_portfolio(self.root, result["archived_id"])["report"]
        self.assertEqual(len(view["trade_history"]), 1)
        self.assertEqual(view["balance"]["status"], "BALANCED")
        fresh = json.loads(self.path.read_text())
        self.assertEqual(len(fresh["trades"]), 0)
        self.assertIn(signal()["id"], fresh["blocked_signal_ids"])
        self.assertIn("created_at", fresh)

    def test_open_position_refuses_and_failed_transition_rolls_back(self):
        engine = self.root / "trader/state/market-engine.json"
        committee = self.root / "trader/state/ai-committee.json"
        engine.write_text(json.dumps({"day": DAY.date().isoformat(), "signals": [signal()],
                                      "orders_possible": False}), encoding="utf-8")
        committee.write_text(json.dumps({"day": DAY.date().isoformat(), "decisions": [decision()],
                                         "last_run": {"status": "DECISIONS_RECORDED"},
                                         "orders_possible": False}), encoding="utf-8")
        PaperLifecycle(load_config(self.root / "trader/settings/paper_lifecycle.json"),
                       self.path, FakeManager(), sector_resolver=FakeSectors()).cycle(DAY, engine, committee)
        request = {"initial_capital_inr": 50000, "confirmation": "START NEW PAPER PORTFOLIO",
                   "request_id": str(uuid.uuid4())}
        before = self.path.read_bytes()
        with self.assertRaisesRegex(PortfolioError, "close open paper positions"):
            start_new(self.root, request)
        self.assertEqual(self.path.read_bytes(), before)
        self.assertTrue(read_control(control_path(self.path))["halted"])
        # A separate flat ledger exercises rollback after the archive is prepared.
        _save(self.path, _blank(load_config(self.root / "trader/settings/paper_lifecycle.json")))
        before = self.path.read_bytes()
        settings = (self.root / "trader/settings/paper_lifecycle.json").read_bytes()
        with patch("india_trader.paper_portfolios._replace_settings", side_effect=OSError("disk failure")):
            with self.assertRaises(OSError):
                start_new(self.root, request)
        self.assertEqual(self.path.read_bytes(), before)
        self.assertEqual((self.root / "trader/settings/paper_lifecycle.json").read_bytes(), settings)
        self.assertEqual(list_portfolios(self.root)["archived"], [])

    def test_interrupted_transition_recovers_old_ledger_and_settings(self):
        from india_trader import paper_portfolios as portfolios
        old_state = self.path.read_bytes()
        settings_path = self.root / "trader/settings/paper_lifecycle.json"
        old_settings = settings_path.read_bytes()
        request = {"initial_capital_inr": 50000, "confirmation": "START NEW PAPER PORTFOLIO",
                   "request_id": str(uuid.uuid4())}
        original_write = portfolios._atomic_bytes
        def interrupted(path, data):
            if Path(path) == self.path:
                raise KeyboardInterrupt("simulated process stop")
            return original_write(path, data)
        with patch("india_trader.paper_portfolios._atomic_bytes", side_effect=interrupted):
            with self.assertRaises(KeyboardInterrupt):
                start_new(self.root, request)
        self.assertNotEqual(settings_path.read_bytes(), old_settings)
        self.assertTrue((self.root / "trader/state/portfolio-transition.json").exists())
        self.assertFalse(recover_transition(self.root))
        self.assertEqual(self.path.read_bytes(), old_state)
        self.assertEqual(settings_path.read_bytes(), old_settings)
        self.assertEqual(list_portfolios(self.root)["archived"], [])
        self.assertTrue(read_control(control_path(self.path))["halted"])

    def test_deployment_backup_preserves_archived_portfolio(self):
        result = start_new(self.root, {"initial_capital_inr": 50000,
            "confirmation": "START NEW PAPER PORTFOLIO", "request_id": str(uuid.uuid4())})
        output = self.root / "backup.tar.gz"
        backup_archive(self.root, output)
        with test_directory() as folder:
            restored = Path(folder)
            (restored / "examples").mkdir()
            (restored / "examples/paper_lifecycle_config.json").write_bytes(
                (Path.cwd() / "examples/paper_lifecycle_config.json").read_bytes())
            restore_archive(restored, output)
            self.assertEqual(list_portfolios(restored)["active"]["id"], result["id"])
            self.assertEqual(len(list_portfolios(restored)["archived"]), 1)
            self.assertEqual(archived_portfolio(restored, result["archived_id"])["manifest"]["id"],
                             result["archived_id"])


class CommitteeUsageTests(unittest.TestCase):
    def setUp(self):
        self.temp = test_directory()
        self.path = Path(self.temp.name) / "ai.json"
        self.now = datetime(2026, 10, 28, 10, 0, tzinfo=IST)
        self.cfg = load_ai_config(Path.cwd() / "examples/ai_committee_config.json")
        self.spec = dict(self.cfg["analysts"][0])
        self.spec["max_calls_per_day"] = 1
        self.state = _blank_state(self.now.date().isoformat())

    def tearDown(self):
        self.temp.cleanup()

    def test_per_agent_budget_and_usage_are_recorded(self):
        class Adapter:
            def invoke(self, spec, prompt, schema, limit):
                return {"answer": {"ok": True}, "usage": {"input_tokens": 10,
                        "output_tokens": 5, "source": "PROVIDER", "quota":
                        {"remaining_requests": 7, "source_header": "x-ratelimit-remaining-requests"}}}
        committee = AICommittee(self.cfg, self.path, adapter=Adapter())
        self.assertTrue(committee._ask(self.spec, "independent", {}, SCHEMA, self.now,
                                       self.state, lambda answer: answer)["ok"])
        self.assertEqual(self.state["usage"]["by_agent"]["AI1"]["successes"], 1)
        self.assertEqual(self.state["usage"]["by_provider"]["codex_cli"]["calls"], 1)
        self.assertEqual(self.state["usage"]["by_provider"]["codex_cli"]["quota_remaining"], 7)
        with self.assertRaisesRegex(CommitteeError, "AI_USAGE_BUDGET"):
            committee._ask(self.spec, "independent", {}, SCHEMA, self.now,
                           self.state, lambda answer: answer)

    def test_rate_limit_cooldown_is_fail_closed(self):
        class Adapter:
            def invoke(self, spec, prompt, schema, limit):
                error = AIProviderError("AI_RATE_LIMIT")
                error.retry_after = 75
                raise error
        self.spec["max_calls_per_day"] = 3
        committee = AICommittee(self.cfg, self.path, adapter=Adapter())
        with self.assertRaisesRegex(CommitteeError, "AI_RATE_LIMIT"):
            committee._ask(self.spec, "independent", {}, SCHEMA, self.now,
                           self.state, lambda answer: answer)
        self.assertEqual(self.state["usage"]["by_provider"]["codex_cli"]["rate_limits"], 1)
        with self.assertRaisesRegex(CommitteeError, "AI_RATE_LIMIT_COOLDOWN"):
            committee._ask(self.spec, "independent", {}, SCHEMA, self.now,
                           self.state, lambda answer: answer)

    def test_unsupported_local_reasoning_and_ai4_provider_are_rejected(self):
        config = json.loads((Path.cwd() / "examples/ai_committee_config.json").read_text())
        config["analysts"][0]["reasoning"] = "high"
        path = Path(self.temp.name) / "config.json"
        path.write_text(json.dumps(config))
        with self.assertRaisesRegex(CommitteeError, "AI_REASONING_UNSUPPORTED"):
            load_ai_config(path)
        config["analysts"][0]["reasoning"] = "default"
        config["judge"]["provider"] = "groq"
        path.write_text(json.dumps(config))
        with self.assertRaisesRegex(CommitteeError, "AI4_MUST_BE_ENABLED_CODEX_JUDGE"):
            load_ai_config(path)


class OptionalWebRouteTests(unittest.TestCase):
    def test_new_route_handlers_register_and_keep_keys_private(self):
        if os.name == "nt":
            self.skipTest("Windows local async test runtime unavailable; this check runs on Linux CI")
        if importlib.util.find_spec("fastapi") is None:
            self.skipTest("optional web packages not installed")
        from india_trader.web_api import create_app
        with test_directory() as folder:
            root = Path(folder)
            (root / "examples").mkdir()
            (root / "examples/paper_lifecycle_config.json").write_bytes(
                (Path.cwd() / "examples/paper_lifecycle_config.json").read_bytes())
            app = create_app(root, token="x" * 32)
            def route(path, method):
                return next(row.endpoint for row in app.routes if row.path == path and
                            method in row.methods)
            class Body:
                def __init__(self, value):
                    self.value = value
                async def body(self):
                    return json.dumps(self.value).encode()
            key = "test-gemini-key-0123456789"
            saved = asyncio.run(route("/api/ai-providers/{provider}/key", "PUT")(
                "gemini", Body({"key": key})))
            self.assertNotIn(key, json.dumps(saved))
            self.assertTrue(route("/api/ai-providers", "GET")()["providers"]["gemini"]["configured"])
            request = {"initial_capital_inr": 25000,
                       "confirmation": "START NEW PAPER PORTFOLIO", "request_id": str(uuid.uuid4())}
            created = asyncio.run(route("/api/paper-portfolios", "POST")(Body(request)))
            self.assertTrue(created["paper_only"])
            self.assertEqual(route("/api/paper-portfolios", "GET")()["active"]["id"], created["id"])
            self.assertFalse(route("/api/ai-providers/{provider}/key", "DELETE")("gemini")
                             ["status"]["configured"])


if __name__ == "__main__":
    unittest.main()
