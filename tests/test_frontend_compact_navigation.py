"""Navigation regression: the background scanner must not own a UI tab.

Source-level assertions complement TypeScript/Vite build checks in CI.
"""
from pathlib import Path
from unittest import TestCase


APP = (Path(__file__).resolve().parents[1] / "frontend/src/App.tsx").read_text(encoding="utf-8")
SESSION = (Path(__file__).resolve().parents[1] / "frontend/src/NextNseSession.tsx").read_text(encoding="utf-8")


class FrontendCompactNavigationTests(TestCase):
    def test_obsolete_scanner_tab_and_coverage_cards_are_removed(self):
        self.assertNotIn("id: 'scanner'", APP)
        self.assertNotIn("function Scanner(", APP)
        self.assertNotIn("Find, verify, then review", APP)
        self.assertNotIn("Securities scanned", APP)
        self.assertNotIn("Not covered", APP)
        self.assertNotIn("onNavigate('scanner')", APP)
        self.assertIn("Background signal screening", APP)

    def test_session_clock_only_renders_in_dashboard(self):
        self.assertEqual(APP.count("<NextNseSession token={token} />"), 1)
        dashboard = APP.split("function Dashboard(", 1)[1].split("function Debate(", 1)[0]
        self.assertIn("<NextNseSession token={token} />", dashboard)
        root = APP.split("export default function App()", 1)[1]
        self.assertNotIn("<NextNseSession", root)
        self.assertIn("compact-session", SESSION)
        self.assertIn('next-session-live-chip', SESSION)
        self.assertIn('<details className="next-session-details">', SESSION)

    def test_all_three_strategy_workspaces_remain(self):
        for tab in ("dashboard", "trading", "swing", "positional", "settings"):
            self.assertIn(f"id: '{tab}'", APP)
        self.assertIn("<OvernightDesk data={data} strategy=\"swing\"", APP)
        self.assertIn("<OvernightDesk data={data} strategy=\"positional\"", APP)
