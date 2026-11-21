"""Pinned upstream swing source: integrity, smoke and deterministic behavior."""
import hashlib
import json
import math
import os
import shutil
import subprocess
import unittest
from pathlib import Path

import numpy as np
import pandas as pd

from vendor.momentum_swing_india.backend import strategy as swing
from vendor.momentum_swing_india.backend import position_sizing as sizing

ROOT = Path(__file__).resolve().parents[1]
UP = ROOT / "vendor" / "momentum_swing_india"


def daily_frame():
    index = pd.bdate_range("2024-01-01", periods=330)
    close = np.linspace(80.0, 210.0, 330)
    return pd.DataFrame({
        "open": close * .998, "high": close * 1.008,
        "low": close * .992, "close": close,
        "volume": np.full(330, 2_000_000.0),
    }, index=index)


class Step4SwingSourceTests(unittest.TestCase):
    def test_00_vendor_sources_keep_lf_on_windows_checkouts(self):
        if shutil.which("git") is None:
            self.skipTest("Git is needed to inspect checkout attributes")
        swing_manifest = json.loads((ROOT / "docs" / "STEP4_SWING_SOURCE_MANIFEST.json").read_text())
        clenow_manifest = json.loads((ROOT / "docs" / "STEP6_CLENOW_SOURCE_MANIFEST.json").read_text())
        paths = ["vendor/momentum_swing_india/" + item["path"]
                 for item in swing_manifest["preserved_files"]]
        paths += [item["local_path"] for item in clenow_manifest["files"]]
        for path in paths:
            with self.subTest(path=path):
                result = subprocess.run(
                    ["git", "-C", str(ROOT), "check-attr", "eol", "--", path],
                    check=True, capture_output=True, text=True,
                    # Windows environment restoration can drop native empty
                    # GIT_CONFIG_VALUE entries. Preserve the complete mapping,
                    # including empty values and all existing trust settings.
                    env=dict(os.environ),
                )
                self.assertEqual(result.stdout.strip(), f"{path}: eol: lf")

    def test_01_source_hashes_match_original_pinned_blobs(self):
        manifest = json.loads((ROOT / "docs" / "STEP4_SWING_SOURCE_MANIFEST.json").read_text())
        self.assertEqual(manifest["upstream_commit"], "7e3443bc00fb8f0639406dcfcf4e4e39a08968bb")
        self.assertEqual(len(manifest["preserved_files"]), 11)
        for item in manifest["preserved_files"]:
            with self.subTest(path=item["path"]):
                b = (UP / item["path"]).read_bytes()
                sha = hashlib.sha1(b"blob " + str(len(b)).encode() + b"\0" + b).hexdigest()
                self.assertEqual(sha, item["sha"])

    def test_02_upstream_license_and_independent_react_app(self):
        self.assertIn("MIT License", (UP / "LICENSE").read_text(encoding="utf-8"))
        self.assertIn("Rohit", (UP / "LICENSE").read_text(encoding="utf-8"))
        self.assertFalse((UP / "frontend" / "index.html").exists())
        self.assertTrue((ROOT / "frontend" / "src" / "App.tsx").exists())

    def test_03_real_vendored_calculators_are_imported(self):
        self.assertEqual(Path(swing.__file__).resolve(), (UP / "backend" / "strategy.py").resolve())
        self.assertEqual(Path(sizing.__file__).resolve(), (UP / "backend" / "position_sizing.py").resolve())
        for name in ("ema", "sma", "rsi", "atr", "momentum_score", "evaluate", "market_regime"):
            self.assertTrue(callable(getattr(swing, name)), name)

    def test_04_core_source_parameters(self):
        self.assertEqual(swing.PARAMS["mom_lookback"], 126)
        self.assertEqual(swing.PARAMS["mom_skip"], 5)
        self.assertEqual(swing.PARAMS["breakout_lookback"], 20)
        self.assertEqual(swing.PARAMS["t1_r"], 1.5)
        self.assertEqual(swing.PARAMS["t2_r"], 2.5)

    def test_05_flat_series_indicators(self):
        df = pd.DataFrame({"close":[100.0]*40, "high":[102.0]*40, "low":[98.0]*40})
        self.assertEqual(float(swing.sma(df.close, 20).iloc[-1]), 100.0)
        self.assertEqual(float(swing.ema(df.close, 20).iloc[-1]), 100.0)
        self.assertAlmostEqual(float(swing.atr(df, 14).iloc[-1]), 4.0)

    def test_06_momentum_positive_and_skips_last_five(self):
        df = daily_frame()
        score = swing.momentum_score(df)
        self.assertTrue(math.isfinite(score))
        self.assertGreater(score, 0)
        changed = df.copy()
        changed.loc[changed.index[-5:], "close"] += 5000
        self.assertEqual(swing.momentum_score(changed), score)
        self.assertIsNone(swing.momentum_score(df.iloc[:80]))

    def test_07_breakout_returns_original_stop_targets(self):
        df = daily_frame()
        close = float(df.close.iloc[-2]) * 1.045
        df.loc[df.index[-1], ["open","high","low","close","volume"]] = [
            close*.998, close*1.008, close*.990, close, 5_000_000.0]
        signal = swing.evaluate("TEST.NS", df, swing.momentum_score(df))
        self.assertIsNotNone(signal)
        self.assertEqual(signal.setup, "BREAKOUT")
        self.assertGreater(signal.entry, signal.stop)
        self.assertEqual(signal.t1, round(signal.entry + 1.5*(signal.entry-signal.stop),2))
        self.assertEqual(signal.t2, round(signal.entry + 2.5*(signal.entry-signal.stop),2))
        self.assertEqual(signal.to_dict()["symbol"], "TEST.NS")

    def test_08_illiquid_candidate_rejected(self):
        df = daily_frame()
        df["volume"] = 1
        self.assertIsNone(swing.evaluate("TEST.NS", df, 1.0))

    def test_09_original_index_regime_logic(self):
        df = daily_frame()
        self.assertEqual(swing.market_regime(df)["state"], "RISK-ON")
        crashed = df.copy()
        crashed.loc[crashed.index[-1], "close"] = 30.0
        self.assertEqual(swing.market_regime(crashed)["state"], "RISK-OFF")

    def test_10_risk_sizing_is_whole_share_and_capped(self):
        cfg = sizing.SizingConfig(capital=500000., risk_pct=.01, max_position_pct=.2)
        r = sizing.size_position(200., 190., 215., 225., cfg)
        self.assertEqual(r["qty"], 500)
        self.assertEqual(r["exposure"], 100000.)
        self.assertEqual(r["risk_amount"], 5000.)
        self.assertLess(r["net_pnl_at_stop"], r["gross_pnl_at_stop"])
        self.assertGreater(r["net_pnl_at_t2"], r["net_pnl_at_t1"])

    def test_11_zero_quantity_and_invalid_stop(self):
        with self.assertRaises(ValueError):
            sizing.size_position(100., 100., 110., 120., sizing.SizingConfig())
        tiny = sizing.SizingConfig(capital=100., max_position_pct=.1)
        self.assertEqual(sizing.size_position(200.,190.,215.,225.,tiny)["qty"], 0)

    def test_12_cost_estimation_is_nonzero(self):
        self.assertGreater(sizing.delivery_costs(100000.,105000.), 0.)
