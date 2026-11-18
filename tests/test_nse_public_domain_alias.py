"""Verified public NSE website alias; redirects cannot change requested data."""
import unittest
from unittest.mock import MagicMock, patch
from india_trader.nse_public_urls import same_nse_resource
from india_trader.earnings_analyst import Fetcher as EarningsFetcher, EarningsError
from india_trader.insider_tracker import Fetcher as InsiderFetcher, InsiderError
from india_trader.company_context import NseIndexReader, ContextError
from india_trader.news_monitor import Fetcher as NewsFetcher, NewsError


class PublicNseAliasTests(unittest.TestCase):
    def test_exact_alias_preserves_route_query_and_archive_origin(self):
        original = 'https://www.nseindia.com/api/example?symbol=RELIANCE&index=equities'
        self.assertTrue(same_nse_resource(original, original.replace('.com/', '.in/')))
        for invalid in ('http://www.nseindia.in/api/example?symbol=RELIANCE&index=equities',
                        original.replace('www.nseindia.com', 'www.nseindia.in.evil.test'),
                        original.replace('/api/example', '/api/other'),
                        original.replace('RELIANCE', 'TCS'),
                        original.replace('www.nseindia.com', 'user@www.nseindia.in'),
                        original.replace('www.nseindia.com', 'www.nseindia.in:444')):
            with self.subTest(invalid=invalid):
                self.assertFalse(same_nse_resource(original, invalid))
        self.assertFalse(same_nse_resource('https://nsearchives.nseindia.com/corporate/a.xml', 'https://www.nseindia.in/corporate/a.xml'))

    def test_all_affected_readers_accept_alias_and_reject_changed_resource(self):
        url = 'https://www.nseindia.com/api/example?symbol=RELIANCE'
        for build, method, error in ((EarningsFetcher, '_request', EarningsError),
                                     (InsiderFetcher, '_request', InsiderError),
                                     (NseIndexReader, '_get', ContextError),
                                     (NewsFetcher, 'get', NewsError)):
            for final, accepted in ((url.replace('.com/', '.in/'), True),
                                    (url.replace('RELIANCE', 'TCS'), False)):
                with self.subTest(reader=build.__name__, final=final):
                    response = MagicMock()
                    response.__enter__.return_value.geturl.return_value = final
                    response.__enter__.return_value.read.return_value = b'[]'
                    response.__enter__.return_value.headers = {}
                    reader = build()
                    if hasattr(reader, 'opener'):
                        reader.opener = MagicMock()
                        reader.opener.open.return_value = response
                    with patch('urllib.request.urlopen', return_value=response):
                        args = (url, 'fixture.json') if method == 'get' else (url,) if method == '_get' else (url, 1000)
                        if accepted:
                            self.assertEqual(getattr(reader, method)(*args), b'[]')
                        else:
                            with self.assertRaises(error):
                                getattr(reader, method)(*args)


    def test_genuine_archive_alias_does_not_expand_to_arbitrary_subdomains(self):
        from india_trader.earnings_analyst import _url as earnings_url
        from india_trader.insider_tracker import _official_xml as insider_url
        old = 'https://nsearchives.nseindia.com/corporate/xbrl/RESULT.xml'
        new = old.replace('.com/', '.in/')
        self.assertTrue(same_nse_resource(old, new))
        for validate, error in ((earnings_url, EarningsError), (insider_url, InsiderError)):
            self.assertEqual(validate(new), new)
            with self.assertRaises(error):
                validate(new.replace('nsearchives.nseindia.in', 'nsearchives.nseindia.in.evil.test'))
