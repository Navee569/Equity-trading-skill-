import tempfile,unittest
from pathlib import Path
from datetime import datetime,timedelta
from india_trader.core import IST
from india_trader.full_rotation_cache import FullRotationCache,read_rotation_snapshot
from india_trader.stream_latency import StreamLatencyTelemetry,read_latency
class FeedReadClockTests(unittest.TestCase):
 def test_live_clock_is_sampled_after_read_while_replay_remains_fixed(self):
  with tempfile.TemporaryDirectory() as temp:
   at=datetime(2026,11,23,12,tzinfo=IST);written=at+timedelta(seconds=3)
   path=Path(temp)/'rotation.json';FullRotationCache(path,now=lambda:written).set_status('CONNECTED',provider='UPSTOX')
   self.assertIsNone(read_rotation_snapshot(path,now=at))
   self.assertIsNotNone(read_rotation_snapshot(path,now=lambda:written))
   self.assertIsNone(read_rotation_snapshot(path,now=lambda:written+timedelta(seconds=91)))
 def test_live_latency_does_not_erase_samples_due_to_older_request_clock(self):
  with tempfile.TemporaryDirectory() as temp:
   at=datetime(2026,11,23,12,tzinfo=IST);written=at+timedelta(seconds=3)
   path=Path(temp)/'latency.json';StreamLatencyTelemetry(path,now=lambda:written)
   self.assertEqual(read_latency(path,now=at)['status'],'STALE')
   self.assertNotEqual(read_latency(path,now=lambda:written)['status'],'STALE')
   self.assertEqual(read_latency(path,now=lambda:written+timedelta(seconds=91))['status'],'STALE')


 def test_dashboard_live_reads_accept_updates_after_request_start(self):
  from unittest.mock import patch
  from india_trader.web_dashboard import snapshot
  with tempfile.TemporaryDirectory() as temp:
   root=Path(temp);at=datetime(2026,11,23,12,tzinfo=IST);written=at+timedelta(seconds=3)
   FullRotationCache(root/'trader/state/market-full-rotation.json',now=lambda:written).set_status('CONNECTED',universe=495,provider='UPSTOX')
   with patch('india_trader.web_dashboard.trading_day',return_value=(True,None)),patch('india_trader.web_dashboard.verified_nse_session',return_value=None),patch('india_trader.web_dashboard.datetime',wraps=datetime) as clock:
    clock.now.side_effect=[at]+[written]*20
    live=snapshot(root)
    self.assertEqual(live['providers']['full_rotation']['status'],'CONNECTED')
    self.assertEqual(live['providers']['stream_status'],'CONNECTED')
    self.assertEqual(live['providers']['full_rotation']['protected_live_depth'],0)
    frozen=snapshot(root,now=at)
    self.assertIsNone(frozen['providers']['full_rotation'])
