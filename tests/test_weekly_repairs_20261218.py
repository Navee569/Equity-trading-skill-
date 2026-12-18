"""Weekly repair regressions: disposable paper state and synthetic source fixtures only."""
from contextlib import closing
from datetime import date, datetime, timedelta
from fractions import Fraction
import hashlib
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from india_trader import deployment as dep, failure_diagnostics as diag
from india_trader import orb_signal_evidence as evidence
from india_trader import positional_evidence_recovery as recovery
from india_trader import swing_entry_session as swing
from india_trader.core import IST
from india_trader.orb_gemini import ORBGeminiError, PROFILE, first_signal, risk_room
from tests import test_orb_gemini_stage4 as orb_fixture
from tests import test_nse_source_evidence_recovery as source_fixture


class WeeklyRepairTests(unittest.TestCase):
    def setUp(self):
        self.temp = TemporaryDirectory(prefix="weekly-repair-", dir=Path.cwd())
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)

    def own_partial(self):
        order = orb_fixture.order()
        order.update(status="PARTIAL", filled_quantity=20, filled_risk_inr=20)
        holding = dict(ticker=order["ticker"], quantity=20, sector=order["sector"],
                       average_cost_inr=100, strategy_version=PROFILE, signal_id=order["signal_id"])
        return order, holding, orb_fixture.ledger(positions=[holding], orders=[order])

    def test_partial_fill_reuses_own_sector_and_preserves_other_sector_limit(self):
        order, holding, state = self.own_partial()
        quantity, reason = risk_room(state, order, orb_fixture.NOW, 100)
        self.assertGreater(quantity, 0)
        self.assertEqual(reason, "READY")
        other = dict(holding, ticker="OTHER.NS", signal_id="OTHER")
        blocked = orb_fixture.ledger(positions=[holding, other], orders=[order])
        self.assertEqual(risk_room(blocked, order, orb_fixture.NOW, 100),
                         (0, "ORB_SLOT_OR_ONE_SECTOR_RULE"))

    def test_partial_fill_requires_matching_policy_signal_sector_and_fresh_mark(self):
        for field, value in (("strategy_version", "intra-orb-legacy-v1"),
                             ("signal_id", "OTHER"), ("sector", "OTHER")):
            with self.subTest(field=field):
                order, holding, state = self.own_partial()
                holding[field] = value
                with self.assertRaises(ORBGeminiError):
                    risk_room(state, order, orb_fixture.NOW, 100)
        order, holding, state = self.own_partial()
        state["last_marks"][order["ticker"]]["at"] = (orb_fixture.NOW-timedelta(seconds=31)).isoformat()
        with self.assertRaisesRegex(ORBGeminiError, "STALE"):
            risk_room(state, order, orb_fixture.NOW, 100)

    def test_swing_missing_index_is_not_an_earnings_blackout(self):
        class Missing:
            def fetch_daily_history(self, *args):
                raise ValueError("private-provider-message")
        flags, outcome = swing._donchian_prerequisites(self.root, {},
            {"source_date": "2026-11-13"}, Missing(), orb_fixture.NOW)
        self.assertEqual(flags, {})
        self.assertEqual(outcome["status"], "DONCHIAN_ENTRY_PREREQUISITE_UNAVAILABLE")
        self.assertEqual(outcome["failure_stage"], "NIFTY500_HISTORY")
        self.assertFalse(outcome["verified"])
        self.assertNotIn("private-provider-message", json.dumps(outcome))

    def test_swing_failure_history_deduplicates_and_survives_expiry(self):
        batch = {"status": "STAGED"}
        row = {"ticker": "AAA.NS", "status": "DONCHIAN_ENTRY_PREREQUISITE_UNAVAILABLE",
               "reason": "NIFTY500_HISTORY_UNAVAILABLE", "verified": False}
        swing._record_entry_validation(batch, row, orb_fixture.NOW)
        swing._record_entry_validation(batch, row, orb_fixture.NOW+timedelta(seconds=15))
        batch["status"] = "EXPIRED"
        self.assertEqual(len(batch["entry_validation_history"]), 1)
        self.assertEqual(batch["entry_validation_history"][0]["observations"], 2)
        for i in range(25):
            swing._record_entry_validation(batch, dict(row, ticker=f"A{i}.NS"), orb_fixture.NOW)
        self.assertEqual(len(batch["entry_validation_history"]), 16)

    def test_failure_history_survives_success_without_changing_paper_ledger(self):
        ledger = self.root/"trader/state/paper-lifecycle.json"
        ledger.parent.mkdir(parents=True)
        ledger.write_bytes(b'original paper ledger sentinel')
        failure = diag.exception_details(ValueError("SECRET_PAYLOAD"), "CHILD_PROCESS")
        dep._record(self.root, "paper", "PROCESS_FAILED", 2, 1, diagnostics={"failure":failure})
        dep._record(self.root, "paper", "CYCLE_OK", 0, 1)
        records = dep.failure_history(self.root, role="paper")["records"]
        self.assertEqual(len(records), 1)
        self.assertNotIn("SECRET_PAYLOAD", json.dumps(records))
        self.assertEqual(ledger.read_bytes(), b'original paper ledger sentinel')

    def test_diagnostic_write_failure_does_not_rollback_worker_health(self):
        with closing(dep.connect(self.root)) as db, db:
            db.execute("CREATE TRIGGER reject_diagnostics BEFORE INSERT ON worker_diagnostics "
                       "BEGIN SELECT RAISE(FAIL, 'fixture diagnostic failure'); END")
        result = dep._record(self.root, "paper", "CYCLE_OK", 0, 1, diagnostics={})
        self.assertFalse(result["diagnostics_recorded"])
        with closing(dep.connect(self.root)) as db:
            self.assertEqual(db.execute("SELECT status FROM worker_status WHERE role='paper'").fetchone()[0], "CYCLE_OK")

    def test_credential_resolution_failure_is_retained_without_secret_text(self):
        with patch.object(dep, "_secret_environment", side_effect=ValueError("PRIVATE_TOKEN")):
            result = dep.run_cycle(self.root, "paper")
        self.assertEqual(result["status"], "STATE_OR_PROCESS_ERROR")
        history = dep.failure_history(self.root)["records"]
        self.assertEqual(history[0]["details"]["failure"]["stage"], "CREDENTIAL_RESOLUTION")
        self.assertNotIn("PRIVATE_TOKEN", json.dumps(history))

    def test_orb_archive_replays_and_detects_tampering(self):
        signal = first_signal(orb_fixture.five_bars(), orb_fixture.NOW, session_normal=True)
        source = {"provider":"UPSTOX", "entry_ready":True, "bars":orb_fixture.five_bars()}
        doc = evidence.snapshot("TEST1.NS", source, orb_fixture.NOW, signal=signal)
        digest = evidence.save(self.root, doc)
        self.assertEqual(evidence.load(self.root, orb_fixture.DAY, digest), doc)
        path = self.root/"trader/state/orb-signal-evidence"/orb_fixture.DAY.isoformat()/(digest+".json")
        path.write_text("{}", encoding="utf-8")
        with self.assertRaisesRegex(ORBGeminiError, "HASH_MISMATCH"):
            evidence.load(self.root, orb_fixture.DAY, digest)

    def test_orb_comparison_keeps_price_tolerance_and_all_identity_fields(self):
        signal = first_signal(orb_fixture.five_bars(), orb_fixture.NOW, session_normal=True)
        raw = {right:signal[left] for left,right in evidence.FIELDS.items()}
        self.assertEqual(evidence.differences(signal, raw), [])
        raw["initial_stop_inr"] = float(signal["stop_inr"])+0.005
        self.assertEqual(evidence.differences(signal, raw), [])
        raw["opening_range_high"] = float(signal["or_high"])+1
        self.assertEqual(evidence.differences(signal, raw), ["opening_range_high"])

    def test_verified_nse_recovery_is_opt_in_and_keeps_source_identity(self):
        from india_trader.market_data_manager import MarketDataManager
        manager = MarketDataManager(root=self.root, now=source_fixture.NOW, audit_path=None)
        rows = [row["stocks"]["AAA.NS"]["bar"] for row in source_fixture.raw_reports()]
        with patch("india_trader.market_data_manager.get_credential", return_value=None), \
             patch.object(manager, "_nse_daily", return_value=[]), \
             patch("india_trader.swing_scan.yahoo_daily_history", return_value=rows), \
             patch.object(recovery, "verified_nse_history", return_value={"provider":"NSE", "bars":rows, "orders_possible":False}) as recover:
            default = manager.fetch_daily_history("AAA.NS", source_fixture.DAY)
            self.assertEqual(default["provider"], "YAHOO")
            recover.assert_not_called()
            verified = manager.fetch_daily_history("AAA.NS", source_fixture.DAY, recover_nse=True)
            self.assertEqual(verified["provider"], "NSE")
            recover.assert_called_once()

    def test_archive_paths_are_portable_and_reject_traversal_or_windows_streams(self):
        relative = "trader/state/overnight/eligibility/source-recovery/2026-11-20/price-AAA.NS.json"
        self.assertEqual(recovery._archive_reference_path(self.root, relative),
                         recovery._archive_reference_path(self.root, relative.replace("/", "\\")))
        for bad in ("../a", "C:/a", relative+":stream", relative.replace("2026-11-20", ".."),
                    relative.replace("2026-11-20", ".. ")):
            with self.subTest(path=bad), self.assertRaises(recovery.EvidenceRecoveryError):
                recovery._archive_reference_path(self.root, bad)

    def test_original_archived_proof_reused_on_windows_despite_bad_newer_candidate(self):
        day, now, isin = source_fixture.DAY, source_fixture.NOW, source_fixture.ISIN
        base = {"as_of":day.isoformat(), "captured_at":datetime.combine(day, datetime.min.time(), IST).isoformat(),
                "stocks":{"AAA.NS":{"source_instrument_isin":isin}}}
        raw = json.dumps(base).encode()
        base_path = self.root/"trader/state/overnight/eligibility"/(day.isoformat()+".json")
        base_path.parent.mkdir(parents=True)
        base_path.write_bytes(raw)
        rows, sources = [], []
        for i in range(260):
            session = day-timedelta(days=259-i)
            payload = source_fixture.archive(session)
            path = self.root/recovery.reports.ROOT/(session.isoformat()+".zip")
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(payload)
            report = recovery.reports.parse(payload, session)
            rows.append(report["stocks"]["AAA.NS"]["bar"])
            sources.append({"as_of":session.isoformat(), "source_url":recovery.reports.URL.format(day=session.strftime("%d%m%y")), "sha256":report["sha256"]})
        proof = {**recovery._common(base, raw, now), "kind":"NSE_RAW_DUAL_SOURCE_PRICE_HISTORY",
                 "ticker":"AAA.NS", "isin":isin, "upstox_sha256":"a"*64, "nse_actions_sha256":"b"*64,
                 "bars":rows, "sources":sources, "history_sha256":recovery._digest(rows),
                 "factors":[{"ex_date":"2026-11-10", "kind":"BONUS", "numerator":2, "denominator":1}]}
        path = self.root/recovery.DEST/day.isoformat()/"price-AAA.NS.json"
        path.parent.mkdir(parents=True)
        path.write_text(json.dumps(proof), encoding="utf-8")
        newer = self.root/recovery.DEST/"2026-11-21"/path.name
        newer.parent.mkdir(parents=True)
        newer.write_text("[]", encoding="utf-8")
        event = {"ex_date":"2026-11-10", "as_of":"2026-11-21"}
        ref = recovery._archived_action(self.root, "AAA.NS", isin, event, "BONUS", Fraction(2), now)
        self.assertNotIn("\\", ref["proof_path"])
        legacy = {**ref, "proof_path":ref["proof_path"].replace("/", "\\"),
                  "base_audit_path":ref["base_audit_path"].replace("/", "\\")}
        recovery._validate_archived_action(self.root, legacy, "AAA.NS", isin, event, "BONUS", Fraction(2), now)
        source_path = self.root/recovery.reports.ROOT/(sources[0]["as_of"]+".zip")
        source_path.write_bytes(b"tampered")
        with self.assertRaisesRegex(recovery.EvidenceRecoveryError, "HASH_MISMATCH"):
            recovery._validate_archived_action(self.root, ref, "AAA.NS", isin, event, "BONUS", Fraction(2), now)
        self.assertEqual(base_path.read_bytes(), raw)


if __name__ == "__main__":
    unittest.main()
