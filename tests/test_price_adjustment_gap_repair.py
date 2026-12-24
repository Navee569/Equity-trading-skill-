"""Deferred regression cases. Fixtures are not genuine eligibility evidence."""
import copy
from datetime import date
from fractions import Fraction
import unittest

from india_trader.positional_evidence_recovery import adjusted_bars
from india_trader.positional_upstox_actions import classify, event_ex_date
from india_trader.swing_corporate_adjust import corroborated_upstox_ratio

FIRST = date(2026, 12, 21)
LAST = date(2026, 12, 23)
ISIN = 'INE323A01034'
TICKER = 'AAA.NS'


def reports():
    return [{'as_of': d, 'stocks': {TICKER: {'bar': {
        'date': d, 'open': 100, 'high': 110, 'low': 90,
        'close': 100, 'volume': 1000}}}}
        for d in ('2026-12-21', '2026-12-22', '2026-12-23')]


def official(purpose, day='2026-12-23'):
    return {'purpose': purpose, 'ex_date': day,
            'classification': 'CAPITAL_PRICE_CHANGE'}


def broker(kind, ratio='2:10', day='2026-12-23'):
    return {'name': kind, 'ratio': ratio, 'expiry_date': day,
            'event_details': []}


def calculate(events, provider_rows, raw=None, first=FIRST):
    return adjusted_bars(TICKER, reports() if raw is None else raw,
        {'stocks': {TICKER: events}},
        {'status': 'success', 'data': provider_rows}, first, LAST, isin=ISIN)


class PriceAdjustmentGapRepairTests(unittest.TestCase):
    def test_same_day_split_and_bonus_compose_exactly(self):
        original = reports()
        before = copy.deepcopy(original)
        bars, factors = calculate([
            official('Face Value Split from Rs 10 to Rs 2'),
            official('Bonus 3:1')],
            [broker('Split'), broker('Bonus', '3:1')], original)
        self.assertEqual(original, before)
        self.assertEqual(bars[0]['close'], 5)
        self.assertEqual(bars[0]['volume'], 20000)
        self.assertEqual(bars[-1]['close'], 100)
        self.assertEqual(len(factors), 2)

    def test_incomplete_same_day_provider_set_is_blocked(self):
        with self.assertRaisesRegex(ValueError, 'EVENT_SET_DISAGREES'):
            calculate([official('Face Value Split from Rs 10 to Rs 2'),
                       official('Bonus 3:1')], [broker('Split')])

    def test_extra_same_day_provider_kind_is_blocked(self):
        with self.assertRaisesRegex(ValueError, 'EVENT_SET_DISAGREES'):
            calculate([official('Bonus 3:1')],
                      [broker('Bonus', '3:1'), broker('Split')])

    def test_duplicate_official_kind_is_blocked(self):
        with self.assertRaisesRegex(ValueError, 'DUPLICATE_KIND_OR_DATE'):
            calculate([official('Bonus 3:1'), official('Bonus 3:1')],
                      [broker('Bonus', '3:1')])

    def test_duplicate_provider_kind_is_blocked(self):
        with self.assertRaisesRegex(ValueError, 'EVENT_SET_DISAGREES'):
            calculate([official('Bonus 3:1')],
                      [broker('Bonus', '3:1'), broker('Bonus', '3:1')])

    def test_same_day_numeric_disagreement_is_blocked(self):
        with self.assertRaisesRegex(ValueError, 'RATIO_DISAGREES'):
            calculate([official('Bonus 3:1')], [broker('Bonus', '1:1')])

    def test_first_session_event_needs_no_prefix_rescale(self):
        for purpose in ('Demerger', 'Rights 2:21',
                        'Face Value Split from Rs 10 to Rs 2'):
            with self.subTest(purpose=purpose):
                raw = reports()
                bars, factors = calculate([official(purpose, str(FIRST))], [], raw)
                self.assertEqual(bars, [r['stocks'][TICKER]['bar'] for r in raw])
                self.assertEqual(factors, [])

    def test_first_session_provider_event_needs_no_prefix_rescale(self):
        bars, factors = calculate([official('Bonus 3:1', str(FIRST))],
                                 [broker('Bonus', '3:1', str(FIRST))])
        self.assertEqual(bars[0]['close'], 100)
        self.assertEqual(factors, [])

    def test_interior_unsupported_valuation_stays_blocked(self):
        for purpose in ('Demerger', 'Rights 2:21'):
            with self.subTest(purpose=purpose), self.assertRaisesRegex(
                    ValueError, 'VERIFIED_PRICE_ADJUSTMENT_REQUIRED'):
                calculate([official(purpose, '2026-12-22')], [])

    def test_later_cutoff_cannot_hide_pre_event_bar(self):
        with self.assertRaisesRegex(ValueError, 'WINDOW_INVALID'):
            calculate([official('Demerger', '2026-12-22')], [],
                      first=date(2026, 12, 22))

    def test_missing_stock_session_remains_blocked(self):
        raw = reports()
        raw[0]['stocks'] = {}
        with self.assertRaisesRegex(ValueError, 'MISSING_SESSION'):
            calculate([official('Demerger', str(FIRST))], [], raw)

    def test_bar_date_must_match_report_date(self):
        raw = reports()
        raw[0]['stocks'][TICKER]['bar']['date'] = '2026-12-20'
        with self.assertRaisesRegex(ValueError, 'WINDOW_INVALID'):
            calculate([official('Demerger', str(FIRST))], [], raw)

    def test_duplicate_or_unsorted_session_is_blocked(self):
        for raw in ([reports()[0], reports()[0], reports()[-1]],
                    list(reversed(reports()))):
            with self.subTest(raw=raw), self.assertRaisesRegex(
                    ValueError, 'WINDOW_INVALID'):
                calculate([], [], raw)

    def test_incomplete_last_session_is_blocked(self):
        with self.assertRaisesRegex(ValueError, 'WINDOW_INVALID'):
            calculate([], [], reports()[:-1])

    def test_ratio_selection_uses_event_date_and_kind(self):
        data = {'status': 'success', 'data': [broker('Split'),
            broker('Split', '1:10', '2026-11-20')]}
        self.assertEqual(corroborated_upstox_ratio(data,
            {'name': 'Split', 'ex_date': str(LAST)}, 'SPLIT', Fraction(5)), '2:10')

    def test_conflicting_explicit_dates_are_blocked(self):
        row = broker('Split')
        row['event_details'] = [{'name': 'Ex Date', 'value': '2026-12-23'},
                               {'name': 'Effective Date', 'value': '2026-12-22'}]
        with self.assertRaisesRegex(ValueError, 'CONFLICTING_EX_DATES'):
            event_ex_date(row)

    def test_explicit_ex_date_owns_classification(self):
        row = broker('Split', day='2026-12-25')
        row['event_details'] = [{'name': 'Ex Date', 'value': str(LAST)}]
        result = classify({'status': 'success', 'data': [row]}, ISIN, FIRST, LAST)
        self.assertEqual(result['events_requiring_rebuild'][0]['ex_date'], str(LAST))

    def test_missing_provider_reply_still_blocks_boundary_event(self):
        with self.assertRaisesRegex(ValueError, 'UNVERIFIED_RESPONSE'):
            adjusted_bars(TICKER, reports(), {'stocks': {TICKER: [
                official('Demerger', str(FIRST))]}}, {'status': 'error'},
                FIRST, LAST, isin=ISIN)
class ActionIdentitySafetyTests(unittest.TestCase):
    def test_unknown_isin_transition_is_not_guessed(self):
        from india_trader.positional_action_identity import resolve
        actual, proof = resolve('.', 'AAA.NS', ISIN, LAST, {'stocks': {}})
        self.assertEqual(actual, ISIN)
        self.assertEqual(proof, {})

    def test_transition_cannot_take_effect_early(self):
        from india_trader.positional_action_identity import resolve
        actual, proof = resolve('.', 'BOSCHLTD.NS', 'INE323A01026',
                                date(2026, 12, 22), {'stocks': {}})
        self.assertEqual(actual, 'INE323A01026')
        self.assertEqual(proof, {})

    def test_missing_official_split_blocks_resolution(self):
        from india_trader.positional_action_identity import resolve
        with self.assertRaisesRegex(ValueError, 'MATCHING_NSE_EVENT_REQUIRED'):
            resolve('.', 'BOSCHLTD.NS', 'INE323A01026', LAST, {'stocks': {}})

    def test_unregistered_identity_proof_is_rejected(self):
        from india_trader.positional_action_identity import validate
        with self.assertRaisesRegex(ValueError, 'PROOF_UNVERIFIED'):
            validate('.', {'upstox_isin': ISIN, 'isin_transition': {}},
                     'AAA.NS', 'INE323A01026', LAST)

    def test_legacy_same_isin_proof_remains_compatible(self):
        from india_trader.positional_action_identity import validate
        validate('.', {}, 'AAA.NS', ISIN, LAST)

    def test_registered_transition_requires_original_sources(self):
        from tempfile import TemporaryDirectory
        from india_trader.positional_action_identity import validate, TRANSITIONS
        entry = TRANSITIONS[0]
        proof = {'upstox_isin': entry['new_isin'], 'isin_transition': {
            'kind': 'NSE_REVIEWED_SPLIT_ISIN_TRANSITION', **entry}}
        with TemporaryDirectory() as root:
            with self.assertRaisesRegex(ValueError, 'ORIGINAL_SOURCE_REQUIRED'):
                validate(root, proof, entry['ticker'], entry['old_isin'], LAST)

    def test_tampered_original_circular_is_rejected(self):
        from tempfile import TemporaryDirectory
        from pathlib import Path
        from india_trader.positional_action_identity import validate, TRANSITIONS, ROOT
        entry = TRANSITIONS[0]
        proof = {'upstox_isin': entry['new_isin'], 'isin_transition': {
            'kind': 'NSE_REVIEWED_SPLIT_ISIN_TRANSITION', **entry}}
        with TemporaryDirectory() as root:
            path = Path(root) / ROOT / entry['sources'][0]['file']
            path.parent.mkdir(parents=True)
            path.write_bytes(b'%PDF-fabricated')
            with self.assertRaisesRegex(ValueError, 'HASH_MISMATCH'):
                validate(root, proof, entry['ticker'], entry['old_isin'], LAST)
    def test_different_provider_isin_requires_original_transition_proof(self):
        with self.assertRaisesRegex(ValueError, 'ACTION_IDENTITY_PROOF_UNVERIFIED'):
            adjusted_bars(TICKER, reports(), {'stocks': {TICKER: []}},
                {'status': 'success', 'data': []}, FIRST, LAST,
                isin='INE323A01026', provider_isin=ISIN)