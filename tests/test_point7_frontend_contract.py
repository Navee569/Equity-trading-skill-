"""Point 7 source-level UI integration and safety regression checks.

These supplement the delegated npm build, Playwright mobile tests and
authenticated Python API tests. They never connect to a market or broker.
"""
from pathlib import Path
from unittest import TestCase

ROOT = Path(__file__).resolve().parents[1]
APP = (ROOT/"frontend/src/App.tsx").read_text(encoding="utf8")
COMP = (ROOT/"frontend/src/StrategyComparison.tsx").read_text(encoding="utf8")
STYLE = (ROOT/"frontend/src/StrategyComparison.css").read_text(encoding="utf8")
API = (ROOT/"frontend/src/api.ts").read_text(encoding="utf8")
WEB = (ROOT/"india_trader/web_api.py").read_text(encoding="utf8")


class Point7FrontendContractTests(TestCase):
    def test_desktop_dashboard_and_mobile_more_show_comparison(self):
        self.assertIn("id: 'comparison'", APP)
        self.assertIn("onNavigate('comparison')", APP)
        self.assertIn("<StrategyComparison data={data} token={token} />", APP)
        self.assertIn("'settings', 'debate', 'comparison'", APP)
        self.assertNotIn("id: 'scanner'", APP)
        self.assertNotIn("function Scanner(", APP)
        self.assertEqual(APP.count("<NextNseSession token={token} />"), 1)

    def test_comparison_is_read_only_and_never_claims_profitable_edge(self):
        self.assertIn("MARK NOT VERIFIED", COMP)
        self.assertIn("MARK OBSERVED", COMP)
        self.assertIn("SAMPLE COUNT MET", COMP)
        self.assertIn("NOT certified outperformance", COMP)
        self.assertIn("independently verified", COMP)
        self.assertIn("NOT_CONFIGURED", (
            ROOT/"frontend/src/types.ts").read_text(encoding="utf8"))
        self.assertNotIn("startPaperPortfolio(", COMP)
        self.assertNotIn("saveSettings(", COMP)
        self.assertNotIn("fetch('/api/settings", COMP)

    def test_actual_deployed_contracts_do_not_default_to_gemini(self):
        self.assertIn("data.trading.strategy_contracts", COMP)
        self.assertIn("data.overnight?.[horizon]?.account?.strategy_contracts", COMP)
        self.assertIn("active?.cost_policy_version", COMP)
        self.assertIn("active?.risk_policy_version", COMP)
        self.assertIn("active?.exit_policy_version", COMP)
        self.assertIn("Maximum one-trade loss", COMP)
        self.assertIn("Daily loss limit", COMP)
        self.assertIn("Portfolio exposure cap", COMP)
        self.assertIn("Sector exposure cap", COMP)
        self.assertIn("READY_OFF_SESSION", COMP)
        self.assertIn("Not observed", COMP)

    def test_comparison_is_authenticated_and_separate_from_streaming_snapshot(self):
        self.assertIn("fetch('/api/strategy-comparison'", API)
        self.assertIn("headers: headers(token)", API)
        self.assertIn('"/api/strategy-comparison", dependencies=[Depends(authorize)]', WEB)
        self.assertNotIn("latest_review(", (
            ROOT/"india_trader/web_dashboard.py").read_text(encoding="utf8"))

    def test_mobile_audit_workspace_uses_scrollable_tables(self):
        self.assertIn("comparison-scroll", COMP)
        self.assertIn("overflow-x: auto", STYLE)
        self.assertIn("@media (max-width: 620px)", STYLE)
        self.assertIn("aria-label", COMP)
        self.assertIn("scope=\"row\"", COMP)
