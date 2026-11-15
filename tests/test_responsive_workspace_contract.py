"""Desktop/mobile navigation invariants complement actual Chromium smoke tests."""
from pathlib import Path
from unittest import TestCase

ROOT = Path(__file__).resolve().parents[1]
APP = (ROOT / "frontend/src/App.tsx").read_text(encoding="utf-8")
CSS = (ROOT / "frontend/src/responsive.css").read_text(encoding="utf-8")
MAIN = (ROOT / "frontend/src/main.tsx").read_text(encoding="utf-8")


class ResponsiveTradingUIContractTests(TestCase):
    def test_no_obsolete_market_scanner_tab(self):
        self.assertNotIn("id: 'scanner'", APP)
        self.assertNotIn("Find, verify, then review", APP)
        self.assertIn("Background signal screening", APP)

    def test_only_four_primary_mobile_tabs_plus_more(self):
        self.assertIn("['dashboard', 'trading', 'swing', 'positional']", APP)
        self.assertIn("['settings', 'debate', 'comparison']", APP)
        self.assertIn('aria-label="More workspaces"', APP)
        self.assertIn("aria-expanded={moreOpen}", APP)
        self.assertIn("aria-controls=\"mobile-more-menu\"", APP)
        self.assertIn("onEscape", APP)
        self.assertIn("setMoreOpen(false)", APP)

    def test_keyboard_and_accessibility_support(self):
        self.assertIn('className="skip-link"', APP)
        self.assertIn('id="main-content"', APP)
        self.assertIn('aria-label="Mobile primary navigation"', APP)
        self.assertIn('aria-label="Additional workspaces"', APP)
        self.assertIn(":focus-visible", CSS)
        self.assertIn("prefers-reduced-motion", CSS)
        self.assertIn("prefers-contrast: more", CSS)

    def test_tablets_and_small_phones_have_layouts(self):
        self.assertIn("max-width: 1024px", CSS)
        self.assertIn("max-width: 780px", CSS)
        self.assertIn("max-width: 680px", CSS)
        self.assertIn("max-width: 390px", CSS)
        self.assertIn("repeat(5, minmax(0, 1fr))", CSS)
        self.assertIn("env(safe-area-inset-bottom", CSS)
        self.assertIn("overflow-x: auto", CSS)

    def test_mobile_overrides_are_loaded_last(self):
        self.assertLess(MAIN.index("import './styles.css'"),
                        MAIN.index("import './responsive.css'"))

    def test_session_only_in_dashboard_and_paper_safety_language_retained(self):
        dashboard = APP.split("function Dashboard(", 1)[1].split("function Debate(", 1)[0]
        self.assertIn("<NextNseSession token={token} />", dashboard)
        root = APP.split("export default function App()", 1)[1]
        self.assertNotIn("<NextNseSession", root)
        self.assertIn("PAPER ONLY", APP)
        self.assertIn("No real broker orders", APP)
        self.assertIn("live_pnl", APP)
